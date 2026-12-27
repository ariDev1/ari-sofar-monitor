"""Phase 8.5B PCU measurement/energy integrity focused regressions.

Synthetic temporary files/transports only; no deployment, production access,
physical commands, serial writes or /mnt access.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import copy

import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_dual import PcuDualScheduler
from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
from ari_sofar.web.energy_balance import (
    combine_power, extract_inverter_power, extract_pcu_modules,
)
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, _owner, _seed_known_pcu_identities,
)
from test_pcu_dual_acquisition import (
    DualPcuTransport, FakeEmsReadiness, FakeSelectorAuthority,
    _advance, _dual_config, _dual_owner,
)
from test_pcu_selected_identity import (
    STAGE1_IDENTITY, _PcuIdentityTransport, _ascii_words, _labor_owner,
    _viewer_device,
)
from test_shared_acquisition import ROOT


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
BASE_WORDS_PCU = {
    0x6044: 1, 0x6020: 2, 0x6021: 21, 0x6022: 21,
    0x602C: 3990, 0x602D: 533, 0x602E: 1, 0x602F: 10,
}


def _set_power_words(words: dict[int, int], power_w: int) -> None:
    raw = int(round(float(power_w) / 10.0))
    words[0x602F] = raw & 0xFFFF


def _selected_snapshot(*, sequence: int, generated: datetime,
                       captured_at: datetime, power_w: int,
                       selector: int = 1, serial: str = "SYNTH-PCU-1",
                       attribution_valid: bool = True,
                       selector_consistent: bool = True,
                       max_age_s: float = 61.0) -> dict:
    raw_power = int(round(float(power_w) / 10.0)) & 0xFFFF
    raw_electrical = [3990, 533, 1, raw_power]
    check = {
        "consistent": bool(selector_consistent),
        "before_raw": [selector],
        "after_raw": [selector if selector_consistent else 2],
        "attribution": "verified" if attribution_valid else "withheld",
        "withheld_reason": (
            None if attribution_valid else
            "selector_inconsistent" if not selector_consistent else
            "identity_unverified"),
        "error_category": (
            None if attribution_valid else
            "selector_inconsistent" if not selector_consistent else
            "selector_identity_issue"),
        "identity_checked": True,
        "identity_verified": bool(attribution_valid),
        "identity_source": "synthetic_verified",
        "identity_module_id": selector,
        "identity_serial_ascii": serial if attribution_valid else None,
        "identity_reason": (
            None if attribution_valid else
            "selector_inconsistent" if not selector_consistent else
            "identity_unverified"),
        "identity": {
            "checked": True, "verified": bool(attribution_valid),
            "source": "synthetic_verified", "module_id": selector,
            "serial_ascii": serial if attribution_valid else None,
            "reason": None if attribution_valid else "identity_unverified",
        },
        "selector_before": selector,
        "selector_after": selector if selector_consistent else 2,
        "before_response_received_at": captured_at.isoformat(),
        "after_response_received_at": captured_at.isoformat(),
    }
    selector_block = {
        "name": "pcu_selector", "address": 0x6044, "count": 1,
        "outcome": "success", "fresh": True, "raw_words": [selector],
        "request_started_at": captured_at.isoformat(),
        "response_received_at": captured_at.isoformat(),
        "max_age_s": max_age_s, "selector_check": check,
    }
    state_block = {
        "name": "pcu_state_temperature", "address": 0x6020, "count": 3,
        "outcome": "success", "fresh": True, "raw_words": [2, 21, 20],
        "request_started_at": captured_at.isoformat(),
        "response_received_at": captured_at.isoformat(),
        "max_age_s": max_age_s, "selector_check": check,
    }
    electrical_block = {
        "name": "pcu_electrical", "address": 0x602C, "count": 4,
        "outcome": "success", "fresh": True, "raw_words": raw_electrical,
        "request_started_at": captured_at.isoformat(),
        "response_received_at": captured_at.isoformat(),
        "max_age_s": max_age_s, "selector_check": check,
    }
    if not attribution_valid:
        for block, raw in ((selector_block, [selector]),
                           (state_block, [2, 21, 20]),
                           (electrical_block, raw_electrical)):
            block.update({
                "outcome": "attribution_withheld", "fresh": False,
                "raw_words": None, "withheld_raw_words": raw,
                "error": "Selected-module attribution withheld",
                "error_category": check["error_category"],
            })
    return {
        "device_id": "inverter_home", "sequence": sequence,
        "generated_at": generated.isoformat(), "read_only": True,
        "physical_write_capability": False,
        "blocks": {
            "pcu_selector": selector_block,
            "pcu_state_temperature": state_block,
            "pcu_electrical": electrical_block,
        },
    }


def _drive_selected_owner_energy(tmp_path, *, kind: str, initial_w: int,
                                 final_w: int, refresh_s: float) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    clock = FakeClock()
    if kind == "ari":
        words = dict(BASE_WORDS_PCU)
        _set_power_words(words, initial_w)
        transport = FakeReadTransport(words=words)
        owner, _ = _owner(tmp_path, transport, clock, pcu_interval_s=30.0)
        _seed_known_pcu_identities(owner)
    else:
        words = {0x602F: int(round(initial_w / 10.0))}
        transport = _PcuIdentityTransport(words=words)
        owner, _ = _labor_owner(
            tmp_path, transport, clock, pcu_interval_s=30.0,
            pcu_identity_interval_s=300.0)
    try:
        owner.run_cycle()
        changed = False
        while clock.now < 30.0:
            step = min(float(refresh_s), 30.0 - clock.now)
            clock.advance(step)
            if not changed and clock.now >= 30.0:
                _set_power_words(transport.words, final_w)
                changed = True
            owner.run_cycle()
        counters = owner.runtime.energy.counters
        charge = counters["integrated_pcu_1_lv_charge_wh"]["value_wh"]
        discharge = counters["integrated_pcu_1_lv_discharge_wh"]["value_wh"]
        net = counters["integrated_pcu_1_lv_net_wh"]["value_wh"]
        expected = 0.5 * 50.0 * 30.0 / 3600.0
        assert expected == pytest.approx(0.20833333333333334)
        assert charge == pytest.approx(expected)
        assert discharge == 0.0
        assert net == pytest.approx(expected)
    finally:
        owner.close()


@pytest.mark.parametrize("kind", ["ari", "labor"])
@pytest.mark.parametrize("refresh_s", [1.0, 5.0, 15.0, 30.0])
@pytest.mark.parametrize("initial_w,final_w", [(50, 0), (0, 50)])
def test_selected_pcu_50_to_0_and_0_to_50_exact_30s_energy_independent_of_refresh(
        tmp_path, kind, refresh_s, initial_w, final_w):
    _drive_selected_owner_energy(
        tmp_path / f"{kind}-{initial_w}-{final_w}-{refresh_s}",
        kind=kind, initial_w=initial_w, final_w=final_w,
        refresh_s=refresh_s)


@pytest.mark.parametrize("refresh_s", [1.0, 5.0, 15.0, 30.0])
@pytest.mark.parametrize("p0,p1", [(50, 0), (0, 50)])
def test_integrator_selected_snapshot_uses_capture_timestamps_and_deduplicates(
        refresh_s, p0, p1):
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = NOW
    generated = t0
    sequence = 0
    while generated <= t0 + timedelta(seconds=30):
        sequence += 1
        capture = t0 if generated < t0 + timedelta(seconds=30) \
            else t0 + timedelta(seconds=30)
        power = p0 if capture == t0 else p1
        snapshot = _selected_snapshot(
            sequence=sequence, generated=generated, captured_at=capture,
            power_w=power)
        integrator.ingest(snapshot, [], generated)
        generated += timedelta(seconds=refresh_s)
    # Final duplicate refresh at 60 s must add nothing.
    sequence += 1
    integrator.ingest(_selected_snapshot(
        sequence=sequence, generated=t0 + timedelta(seconds=60),
        captured_at=t0 + timedelta(seconds=30), power_w=p1),
        [], t0 + timedelta(seconds=60))
    expected = 0.5 * 50.0 * 30.0 / 3600.0
    charge = integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"]
    discharge = integrator.counters[
        "integrated_pcu_1_lv_discharge_wh"]["value_wh"]
    net = integrator.counters["integrated_pcu_1_lv_net_wh"]["value_wh"]
    assert charge == pytest.approx(expected)
    assert discharge == 0.0
    assert net == pytest.approx(expected)


def test_invalid_selector_attribution_breaks_integration_continuity():
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = NOW
    valid0 = _selected_snapshot(
        sequence=1, generated=t0, captured_at=t0, power_w=100)
    integrator.ingest(valid0, [], t0)
    # Cached snapshots between captures are not new observations.
    for index in range(1, 10):
        at = t0 + timedelta(seconds=index)
        integrator.ingest(_selected_snapshot(
            sequence=1 + index, generated=at, captured_at=t0,
            power_w=100), [], at)
    assert integrator.counters[
        "integrated_pcu_1_lv_charge_wh"]["value_wh"] == 0.0
    # Invalid selector attribution at an actual capture timestamp breaks
    # continuity rather than integrating the previous cached sample.
    invalid_at = t0 + timedelta(seconds=10)
    integrator.ingest(_selected_snapshot(
        sequence=20, generated=invalid_at, captured_at=invalid_at,
        power_w=100, attribution_valid=False, selector_consistent=False),
        [], invalid_at)
    # A new valid capture establishes a fresh baseline and does not bridge the
    # invalid interval.
    new_base = t0 + timedelta(seconds=20)
    integrator.ingest(_selected_snapshot(
        sequence=21, generated=new_base, captured_at=new_base, power_w=100),
        [], new_base)
    assert integrator.counters[
        "integrated_pcu_1_lv_charge_wh"]["value_wh"] == 0.0
    final = t0 + timedelta(seconds=40)
    integrator.ingest(_selected_snapshot(
        sequence=22, generated=final, captured_at=final, power_w=100),
        [], final)
    assert integrator.counters[
        "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(
            100.0 * 20.0 / 3600.0)


def test_selected_owner_invalid_selector_attribution_breaks_energy_continuity(
        tmp_path):
    class MismatchOnceTransport(FakeReadTransport):
        def __init__(self, words):
            super().__init__(words=words)
            self._selector_reads = 0

        def read_holding_registers(self, address, quantity):
            if address == 0x6044:
                self._selector_reads += 1
                if self._selector_reads == 4:
                    self.calls.append((address, quantity))
                    return [2]
            return super().read_holding_registers(address, quantity)

    clock = FakeClock()
    words = dict(BASE_WORDS_PCU)
    _set_power_words(words, 100)
    transport = MismatchOnceTransport(words)
    owner, _ = _owner(tmp_path, transport, clock, pcu_interval_s=30.0)
    _seed_known_pcu_identities(owner)
    try:
        owner.run_cycle()  # t=0 valid capture baseline
        clock.advance(30.0)
        invalid = owner.run_cycle()  # selector bracket mismatch at t=30
        assert invalid["blocks"]["pcu_electrical"]["outcome"] == \
            "attribution_withheld"
        clock.advance(30.0)
        owner.run_cycle()  # t=60 valid new baseline
        clock.advance(30.0)
        owner.run_cycle()  # t=90 valid segment t60->t90
        charge = owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"]
        assert charge == pytest.approx(100.0 * 30.0 / 3600.0)
    finally:
        owner.close()


def test_selected_live_serial_conflicts_with_historical_identity_rejected(
        tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        historical_raw = [1] + _ascii_words("OLD-HISTORICAL-SERIAL")
        owner._pcu_investigation_last_verified_result = {
            "modules": {
                "1": {
                    "module_id": 1,
                    "serial_ascii": "OLD-HISTORICAL-SERIAL",
                    "identity": {
                        "module_id": 1,
                        "serial_ascii": "OLD-HISTORICAL-SERIAL",
                        "raw_words": historical_raw,
                    },
                }
            }
        }
        snapshot = owner.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["consistent"] is True
        assert check["attribution"] == "withheld"
        assert check["identity_verified"] is False
        assert check["identity_reason"] == "identity_conflict_historical"
        assert check["selected_identity"]["verified"] is False
        for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
            assert snapshot["blocks"][name]["outcome"] == "attribution_withheld"
        assert not owner.pcu_selected_identity_store.path.exists()
        # No PCU energy may be integrated from conflicted attribution.
        charge = owner.runtime.energy.counters.get(
            "integrated_pcu_1_lv_charge_wh", {}).get("value_wh", 0.0)
        assert charge == 0.0
    finally:
        owner.close()


def test_dual_startup_live_serial_conflict_with_persisted_history_rejected(
        tmp_path):
    clock = FakeClock()
    owner, transport, authority, _ = _dual_owner(tmp_path)
    try:
        snapshot = _advance(owner, clock, 150.0)
        assert snapshot["pcu_dual"]["modules"]["2"]["serial_ascii"] == \
            "ARI-PCU-0002"
        persisted = snapshot["pcu_dual_last_verified"]
        capture = persisted.get("capture") if isinstance(
            persisted.get("capture"), dict) else persisted
        assert capture["identity"]["serial_ascii"] == "ARI-PCU-0002"
        config = owner.config
    finally:
        owner.close()
    # Restart with a different live PCU1 serial than the persisted history.
    clock2 = FakeClock()
    transport2 = DualPcuTransport(clock2)
    transport2.modules[1]["identity"] = [1] + _ascii_words("ARI-PCU-CONFLICT")
    authority2 = FakeSelectorAuthority(transport2)
    restarted = LocalAcquisitionOwner(
        config, transport=transport2, clock=clock2.monotonic,
        wall_clock=clock2.wall, pcu_selector_authority=authority2,
        ems_readiness_client=FakeEmsReadiness())
    restarted.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(restarted, clock2, 10.0)
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert "startup_pcu1_identity_conflict_historical" in \
            (str(gate.get("probe_error")) + " " + " ".join(gate.get("blockers") or []))
        assert authority2.calls == []
        assert snapshot["pcu_dual"]["modules"]["1"]["serial_ascii"] != \
            "ARI-PCU-CONFLICT"
    finally:
        restarted.close()


def _dual_snapshot_for_balance(*, now: datetime, p1_age_s: float = 25.0,
                               p2_age_s: float = 45.0) -> dict:
    def module_entry(module_id, serial, age_s):
        stamp = (now - timedelta(seconds=age_s)).isoformat()
        raw_identity = [module_id] + _ascii_words(serial)
        return {
            "fresh": True,
            "freshness_max_age_s": 61.0 if module_id == 1 else 121.0,
            "captured_at": stamp,
            "data": {
                "identity": {"module_id": module_id,
                             "serial_ascii": serial},
                "state_temperature": {"state_code": 2},
                "electrical": {"lv_voltage_v": 53.3, "lv_current_a": 0.1,
                               "lv_power_w": 100.0 if module_id == 1 else 200.0},
                "calculated_lv_vi_w": 5.33,
            },
            "raw_blocks": {
                "identity": {"outcome": "success",
                             "raw_words": raw_identity,
                             "response_received_at": stamp},
                "state_temperature": {"outcome": "success",
                                      "raw_words": [2, 21, 20],
                                      "response_received_at": stamp},
                "electrical": {"outcome": "success",
                               "raw_words": [3990, 533, 1, 10],
                               "response_received_at": stamp},
            },
        }
    return {
        "pcu_dual": {
            "enabled": True,
            "cadence": {"poll_interval_s": 1.0,
                        "pcu1_interval_s": 30.0,
                        "pcu2_interval_s": 60.0,
                        "energy_max_gap_s": 90.0},
            "restoration": {"required": False, "verified": True},
            "modules": {
                "1": module_entry(1, "ARI-PCU-0001", p1_age_s),
                "2": module_entry(2, "ARI-PCU-0002", p2_age_s),
            },
        }
    }


def test_dual_pcu_freshness_uses_acquisition_window_not_generic_15s():
    snapshot = _dual_snapshot_for_balance(now=NOW, p1_age_s=25.0,
                                          p2_age_s=30.0)
    modules = extract_pcu_modules(snapshot, {"measurements": []}, NOW)
    assert modules[1]["fresh"] is True
    assert modules[2]["fresh"] is True
    assert modules[1]["freshness"] == "live"
    assert modules[2]["freshness"] == "live"
    combined = combine_power(
        extract_inverter_power({"measurements": []}, NOW), modules)
    assert combined["combined_pcu_low_side_power_w"]["available"] is True
    assert combined["combined_pcu_low_side_power_w"]["value"] == 300.0
    # Beyond the module's own acquisition freshness window it is no longer live.
    too_old = _dual_snapshot_for_balance(
        now=NOW, p1_age_s=62.0, p2_age_s=122.0)
    old_modules = extract_pcu_modules(too_old, {"measurements": []}, NOW)
    assert old_modules[1]["fresh"] is False
    assert old_modules[2]["fresh"] is False


def test_dual_live_serial_conflicts_with_persisted_history_withheld():
    snapshot = _dual_snapshot_for_balance(
        now=NOW, p1_age_s=5.0, p2_age_s=5.0)
    persisted = {
        "module": 2, "selector": 2,
        "captured_at": (NOW - timedelta(seconds=60)).isoformat(),
        "identity": {
            "module_id": 2,
            "serial_ascii": "ARI-PCU-HISTORICAL-2",
            "raw_words": [2] + _ascii_words("ARI-PCU-HISTORICAL-2"),
        },
        "restoration": {
            "journal": {
                "original_pcu1_identity_raw_words":
                    [1] + _ascii_words("ARI-PCU-0001"),
            }
        },
    }
    snapshot["pcu_dual_last_verified"] = persisted
    modules = extract_pcu_modules(snapshot, {"measurements": []}, NOW)
    assert modules[1]["identity_verified"] is True
    assert modules[1]["fresh"] is True
    assert modules[2]["identity_verified"] is False
    assert modules[2]["identity_reason"] == "identity_conflict_historical"
    assert modules[2]["fresh"] is False
    assert modules[2]["attribution_withheld"] is True
    assert modules[2]["low_side_power_w"]["value"] is None
    # A conflicting persisted PCU1 restoration identity also rejects module 1.
    snapshot["pcu_dual_last_verified"]["identity"]["serial_ascii"] = \
        "ARI-PCU-0002"
    snapshot["pcu_dual_last_verified"]["identity"]["raw_words"] = \
        [2] + _ascii_words("ARI-PCU-0002")
    snapshot["pcu_dual_last_verified"]["restoration"]["journal"][
        "original_pcu1_identity_raw_words"] = \
        [1] + _ascii_words("ARI-PCU-HISTORICAL-1")
    conflicted = extract_pcu_modules(snapshot, {"measurements": []}, NOW)
    assert conflicted[1]["identity_verified"] is False
    assert conflicted[1]["identity_reason"] == "identity_conflict_historical"


def test_selected_pcu_freshness_uses_block_acquisition_window():
    captured = (NOW - timedelta(seconds=25)).isoformat()
    check = {
        "consistent": True, "before_raw": [1], "after_raw": [1],
        "attribution": "verified", "identity_verified": True,
        "identity_checked": True, "identity_module_id": 1,
        "identity_serial_ascii": "SQ200402K5C233091358",
        "identity_reason": None,
        "identity": {"verified": True, "module_id": 1,
                     "serial_ascii": "SQ200402K5C233091358"},
    }
    latest = {"measurements": [
        {"name": "pcu_selector", "value": 1, "unit": "code",
         "response_received_at": captured, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
        {"name": "pcu_selected_lv_voltage_v", "value": 52.6, "unit": "V",
         "response_received_at": captured, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
        {"name": "pcu_selected_lv_current_a", "value": 0.6, "unit": "A",
         "response_received_at": captured, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
        {"name": "pcu_selected_lv_power_w", "value": 50.0, "unit": "W",
         "response_received_at": captured, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
    ]}
    snapshot = {
        "blocks": {
            "pcu_selector": {
                "name": "pcu_selector", "address": 0x6044, "count": 1,
                "outcome": "success", "fresh": True, "raw_words": [1],
                "response_received_at": captured, "max_age_s": 61.0,
                "selector_check": check,
            },
            "pcu_electrical": {
                "name": "pcu_electrical", "address": 0x602C, "count": 4,
                "outcome": "success", "fresh": True,
                "raw_words": [4002, 526, 6, 5],
                "response_received_at": captured, "max_age_s": 61.0,
                "selector_check": check,
            },
        },
        "pcu_investigation_last_verified": {
            "modules": {
                "1": {"module_id": 1,
                      "serial_ascii": "SQ200402K5C233091358"}
            }
        },
    }
    modules = extract_pcu_modules(snapshot, latest, NOW)
    assert modules[1]["identity_verified"] is True
    assert modules[1]["fresh"] is True
    assert modules[1]["freshness"] == "live"
    assert modules[1]["low_side_power_w"]["value"] == 50.0
    # A live serial conflicting with the historical selected serial is withheld.
    conflict_snapshot = copy.deepcopy(snapshot)
    conflict_snapshot["pcu_investigation_last_verified"]["modules"]["1"][
        "serial_ascii"] = "DIFFERENT-HISTORICAL-SERIAL"
    conflict = extract_pcu_modules(conflict_snapshot, latest, NOW)
    assert conflict[1]["identity_verified"] is False
    assert conflict[1]["fresh"] is False
    assert conflict[1]["attribution_withheld"] is True
    assert conflict[1]["identity_reason"] == "identity_conflict_historical"


@pytest.mark.parametrize("refresh_s", [1.0, 5.0, 15.0, 30.0])
@pytest.mark.parametrize("p0,p1", [(50, 0), (0, 50)])
def test_dual_record_module_sample_exact_linear_30s_and_dedup(
        refresh_s, p0, p1):
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = NOW
    integrator.record_pcu_module_sample(
        1, p0, captured_at=t0, valid=True, max_gap_s=90.0)
    # Repeated cached observations at the same actual capture timestamp add no
    # energy or observations regardless of snapshot refresh cadence.
    for index in range(1, int(round(30.0 / refresh_s))):
        integrator.record_pcu_module_sample(
            1, p0, captured_at=t0, valid=True, max_gap_s=90.0)
    integrator.record_pcu_module_sample(
        1, p1, captured_at=t0 + timedelta(seconds=30), valid=True,
        max_gap_s=90.0)
    expected = 0.5 * 50.0 * 30.0 / 3600.0
    charge = integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"]
    discharge = integrator.counters[
        "integrated_pcu_1_lv_discharge_wh"]["value_wh"]
    net = integrator.counters["integrated_pcu_1_lv_net_wh"]["value_wh"]
    assert charge == pytest.approx(expected)
    assert discharge == 0.0
    assert net == pytest.approx(expected)


@pytest.mark.parametrize("refresh_s", [1.0, 5.0])
@pytest.mark.parametrize("p0,p1", [(50, 0), (0, 50)])
def test_dual_owner_owner_50_to_0_and_0_to_50_exact_30s_capture_energy(
        tmp_path, refresh_s, p0, p1):
    owner, transport, authority, clock = _dual_owner(tmp_path)
    try:
        transport.modules[1]["electrical"][3] = int(round(p0 / 10.0))
        snapshot = owner.run_cycle()
        steps = 0
        while snapshot["pcu_dual"]["modules"]["1"]["capture_count"] < 1 and \
                steps < 100:
            clock.advance(refresh_s)
            snapshot = owner.run_cycle()
            steps += 1
        assert snapshot["pcu_dual"]["modules"]["1"]["capture_count"] == 1
        first_capture = snapshot["pcu_dual"]["modules"]["1"]["captured_at"]
        transport.modules[1]["electrical"][3] = int(round(p1 / 10.0))
        while snapshot["pcu_dual"]["modules"]["1"]["capture_count"] < 2 and \
                steps < 200:
            clock.advance(refresh_s)
            snapshot = owner.run_cycle()
            steps += 1
        assert snapshot["pcu_dual"]["modules"]["1"]["capture_count"] == 2
        second_capture = snapshot["pcu_dual"]["modules"]["1"]["captured_at"]
        assert (datetime.fromisoformat(second_capture) -
                datetime.fromisoformat(first_capture)).total_seconds() == 30.0
        expected = 0.5 * 50.0 * 30.0 / 3600.0
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(
                expected)
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_discharge_wh"]["value_wh"] == 0.0
    finally:
        owner.close()


def test_dual_pcu2_live_serial_conflict_with_persisted_history_rejected(
        tmp_path):
    clock = FakeClock()
    owner, transport, authority, _ = _dual_owner(tmp_path)
    try:
        _advance(owner, clock, 150.0)
        assert owner._pcu_dual.modules["2"]["serial_ascii"] == "ARI-PCU-0002"
        config = owner.config
    finally:
        owner.close()
    clock2 = FakeClock()
    transport2 = DualPcuTransport(clock2)
    transport2.modules[2]["identity"] = [2] + _ascii_words("ARI-PCU-CONFLICT-2")
    authority2 = FakeSelectorAuthority(transport2)
    restarted = LocalAcquisitionOwner(
        config, transport=transport2, clock=clock2.monotonic,
        wall_clock=clock2.wall, pcu_selector_authority=authority2,
        ems_readiness_client=FakeEmsReadiness())
    restarted.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(restarted, clock2, 180.0)
        dual = snapshot["pcu_dual"]
        assert dual["modules"]["2"]["serial_ascii"] is None
        assert dual["modules"]["2"]["capture_count"] == 0
        assert dual["captures"]["pcu2_success"] == 0
        assert dual["captures"]["pcu2_failures"] >= 1
        assert dual["restoration"]["required"] is False
        assert dual["restoration"]["verified"] is True
        assert transport2.selector == 1
        assert restarted.runtime.energy.counters.get(
            "integrated_pcu_2_lv_charge_wh", {}).get("value_wh", 0.0) == 0.0
    finally:
        restarted.close()


@pytest.mark.parametrize("conflict_module", [1, 2])
def test_dual_cross_store_persisted_investigation_identity_conflict_rejected(
        tmp_path, conflict_module):
    from test_pcu_telemetry import PcuFakeTransport, PcuInvestigationTransaction
    owner, transport, authority, clock = _dual_owner(tmp_path)
    try:
        result = PcuInvestigationTransaction(
            transport=PcuFakeTransport(), offline=True).run()
        assert result["ok"] is True
        owner.pcu_last_verified_store.save_result(result)
        config = owner.config
    finally:
        owner.close()
    clock2 = FakeClock()
    transport2 = DualPcuTransport(clock2)
    transport2.modules[conflict_module]["identity"] = (
        [conflict_module] + _ascii_words(f"ARI-PCU-CONFLICT-{conflict_module}"))
    authority2 = FakeSelectorAuthority(transport2)
    restarted = LocalAcquisitionOwner(
        config, transport=transport2, clock=clock2.monotonic,
        wall_clock=clock2.wall, pcu_selector_authority=authority2,
        ems_readiness_client=FakeEmsReadiness())
    restarted.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(
            restarted, clock2, 10.0 if conflict_module == 1 else 180.0)
        dual = snapshot["pcu_dual"]
        if conflict_module == 1:
            gate = dual["startup_gate"]
            assert gate["ready"] is False
            assert "startup_pcu1_identity_conflict_historical" in (
                str(gate.get("probe_error")) + " " +
                " ".join(gate.get("blockers") or []))
            assert authority2.calls == []
            assert dual["modules"]["1"]["serial_ascii"] != \
                "ARI-PCU-CONFLICT-1"
        else:
            assert dual["modules"]["1"]["serial_ascii"] == "ARI-PCU-0001"
            assert dual["modules"]["2"]["serial_ascii"] is None
            assert dual["captures"]["pcu2_success"] == 0
            assert transport2.selector == 1
            assert restarted.runtime.energy.counters.get(
                "integrated_pcu_2_lv_charge_wh", {}).get("value_wh", 0.0) == 0.0
    finally:
        restarted.close()


def test_selected_missing_electrical_timestamp_breaks_continuity():
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = NOW
    integrator.ingest(_selected_snapshot(
        sequence=1, generated=t0, captured_at=t0, power_w=100), [], t0)
    # Cached selector/state timestamps must not timestamp old electrical words.
    t1 = t0 + timedelta(seconds=10)
    snapshot = _selected_snapshot(
        sequence=2, generated=t1, captured_at=t1, power_w=0)
    snapshot["blocks"]["pcu_electrical"]["response_received_at"] = None
    integrator.ingest(snapshot, [], t1)
    assert integrator.counters[
        "integrated_pcu_1_lv_charge_wh"]["value_wh"] == 0.0
    t2 = t0 + timedelta(seconds=20)
    integrator.ingest(_selected_snapshot(
        sequence=3, generated=t2, captured_at=t2, power_w=0), [], t2)
    assert integrator.counters[
        "integrated_pcu_1_lv_charge_wh"]["value_wh"] == 0.0
    t3 = t0 + timedelta(seconds=40)
    integrator.ingest(_selected_snapshot(
        sequence=4, generated=t3, captured_at=t3, power_w=50), [], t3)
    assert integrator.counters[
        "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(
            0.5 * 50.0 * 20.0 / 3600.0)


def test_owner_conflicting_legacy_history_sources_reject_selected_live(
        tmp_path):
    clock = FakeClock()
    transport = _PcuIdentityTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        historical_serial = "OLD-HISTORICAL-SERIAL"
        historical_raw = [1] + _ascii_words(historical_serial)
        owner._pcu_investigation_last_verified_result = {
            "modules": {"1": {
                "module_id": 1, "serial_ascii": historical_serial,
                "identity": {"module_id": 1,
                             "serial_ascii": historical_serial,
                             "raw_words": historical_raw},
            }}
        }
        owner._pcu_dual_last_verified_result = {
            "module": 2, "selector": 2,
            "identity": {"module_id": 2,
                         "serial_ascii": "ARI-PCU-0002"},
            "restoration": {"journal": {
                "original_pcu1_identity_raw_words": STAGE1_IDENTITY,
            }},
        }
        conflict = owner._legacy_pcu_known_identities()
        assert conflict[1]["conflict"] is True
        assert conflict[1]["source"] == "identity_conflict_historical"
        assert conflict[1]["serial_ascii"] is None
        snapshot = owner.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["attribution"] == "withheld"
        assert check["identity_verified"] is False
        assert check["identity_reason"] == "identity_conflict_historical"
        assert snapshot["blocks"]["pcu_electrical"]["outcome"] == \
            "attribution_withheld"
        assert not owner.pcu_selected_identity_store.path.exists()
    finally:
        owner.close()


def test_viewer_cross_source_historical_identity_conflicts_withheld(tmp_path):
    # Selected live serial conflicts with persisted dual PCU 1 restoration
    # history, and the snapshot projection must withhold it too.
    clock = FakeClock()
    transport = _PcuIdentityTransport()
    owner, _ = _labor_owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
    finally:
        owner.close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    device = _viewer_device(tmp_path)
    latest_before = snapshot_to_latest(snapshot, device, catalogue)
    before_by_name = {
        item["name"]: item for item in latest_before["measurements"]}
    assert before_by_name["pcu_selected_lv_power_w"]["value"] == 50.0
    assert before_by_name["pcu_selected_lv_power_w"]["fresh"] is True
    persisted_pcu1_raw = [1] + _ascii_words("DIFFERENT-DUAL-PCU1")
    conflict_snapshot = copy.deepcopy(snapshot)
    conflict_snapshot["pcu_dual_last_verified"] = {
        "module": 2, "selector": 2,
        "identity": {"module_id": 2, "serial_ascii": "ARI-PCU-0002",
                     "raw_words": [2] + _ascii_words("ARI-PCU-0002")},
        "restoration": {"journal": {
            "original_pcu1_identity_raw_words": persisted_pcu1_raw,
        }},
    }
    latest_conflict = snapshot_to_latest(
        conflict_snapshot, device, catalogue)
    after_by_name = {
        item["name"]: item for item in latest_conflict["measurements"]}
    assert "pcu_selected_lv_power_w" not in after_by_name or (
        after_by_name["pcu_selected_lv_power_w"]["value"] is None and
        after_by_name["pcu_selected_lv_power_w"]["fresh"] is False)
    # The latest-payload path must use the same capture timestamps as the
    # actual owner snapshot (its wall clock is 2026-12-24, not NOW).
    stamp = snapshot["blocks"]["pcu_electrical"]["response_received_at"]
    latest_payload = {"measurements": [
        {"name": "pcu_selector", "value": 1, "unit": "code",
         "response_received_at": stamp, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
        {"name": "pcu_selected_lv_voltage_v", "value": 52.7, "unit": "V",
         "response_received_at": stamp, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
        {"name": "pcu_selected_lv_current_a", "value": 1.0, "unit": "A",
         "response_received_at": stamp, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
        {"name": "pcu_selected_lv_power_w", "value": 50.0, "unit": "W",
         "response_received_at": stamp, "fresh": True,
         "communication_outcome": "success", "decode_outcome": "success"},
    ]}
    snapshot_now = datetime.fromisoformat(stamp)
    modules = extract_pcu_modules(
        conflict_snapshot, latest_payload, snapshot_now)
    # Selected module must be withheld on cross-source historical conflict.
    assert modules[1]["identity_verified"] is False
    assert modules[1]["fresh"] is False
    assert modules[1]["identity_reason"] == "identity_conflict_historical"

    # Dual live module1 serial conflicts with investigation history.
    dual_snapshot = _dual_snapshot_for_balance(
        now=NOW, p1_age_s=5.0, p2_age_s=5.0)
    dual_snapshot["pcu_investigation_last_verified"] = {
        "modules": {"1": {
            "module_id": 1, "serial_ascii": "DIFFERENT-HISTORY-PCU1",
            "identity": {"module_id": 1,
                         "serial_ascii": "DIFFERENT-HISTORY-PCU1",
                         "raw_words": [1] + _ascii_words(
                             "DIFFERENT-HISTORY-PCU1")},
        }}
    }
    dual_modules = extract_pcu_modules(
        dual_snapshot, {"measurements": []}, NOW)
    assert dual_modules[1]["identity_verified"] is False
    assert dual_modules[1]["identity_reason"] == \
        "identity_conflict_historical"
    assert dual_modules[1]["fresh"] is False
    assert dual_modules[1]["low_side_power_w"]["value"] is None
    assert dual_modules[2]["identity_verified"] is True


def test_snapshot_projection_withholds_dual_module_conflicting_with_history(
        tmp_path):
    snapshot = _dual_snapshot_for_balance(
        now=NOW, p1_age_s=5.0, p2_age_s=5.0)
    snapshot.update({
        "catalogue_id": "sofar_hyd_g3_v06",
        "catalogue_version": "0.6.0",
        "config_digest": "synthetic-digest",
        "gateway": {
            "channel": "inverter_1", "slave_id": 1,
            "gateway_session_id": None,
        },
        "sequence": 1,
        "generated_at": NOW.isoformat(),
        "cycle_started_at": NOW.isoformat(),
        "cycle_completed_at": NOW.isoformat(),
    })
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    device = _viewer_device(tmp_path)
    latest = snapshot_to_latest(snapshot, device, catalogue)
    by_name = {item["name"]: item for item in latest["measurements"]}
    assert by_name["pcu_module_1_lv_power_w"]["value"] == 100.0
    assert by_name["pcu_module_1_lv_power_w"]["fresh"] is True
    assert by_name["pcu_module_2_lv_power_w"]["value"] == 200.0
    snapshot["pcu_investigation_last_verified"] = {
        "modules": {"1": {
            "module_id": 1, "serial_ascii": "DIFFERENT-HISTORY-PCU1",
            "identity": {
                "module_id": 1, "serial_ascii": "DIFFERENT-HISTORY-PCU1",
                "raw_words": [1] + _ascii_words("DIFFERENT-HISTORY-PCU1"),
            },
        }}
    }
    latest_conflict = snapshot_to_latest(snapshot, device, catalogue)
    by_name = {
        item["name"]: item for item in latest_conflict["measurements"]}
    assert "pcu_module_1_lv_power_w" not in by_name
    assert "pcu_module_1_serial" not in by_name
    assert by_name["pcu_module_2_lv_power_w"]["value"] == 200.0
    assert by_name["pcu_module_2_lv_power_w"]["fresh"] is True
