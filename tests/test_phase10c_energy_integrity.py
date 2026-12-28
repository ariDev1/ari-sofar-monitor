"""Phase 10C directional energy integrity and watermark regressions.

Synthetic NumPy-free reference cases only.  No serial port, gateway, inverter,
production database or service is touched.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ari_sofar.energy_accounting import (
    accumulate_energy_samples, directional_kwh_from_counter_totals,
    segment_directional_energy_wh,
)
from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
from ari_sofar.local_acquisition.recorder import LocalAcquisitionRecorder

from test_phase8_2b_energy import BASE, _sample, _snapshot


def _i16(value):
    return int(round(float(value) / 10.0)) & 0xFFFF


def _u16(value):
    return int(round(float(value) / 10.0)) & 0xFFFF


def _all_channel_snapshot(sequence, at, *, battery=100.0,
                          inverter=100.0, inverter_phases=(30.0, 20.0, 10.0),
                          pcc=80.0, pcc_phases=(20.0, 30.0, 30.0),
                          load=60.0, load_phases=(20.0, 20.0, 20.0),
                          pv1=100.0, pv2=50.0):
    snapshot = _snapshot(sequence, at, battery_power=battery,
                         inverter_power=inverter, pcc_power=pcc,
                         load_power=load, pv_power=pv1)
    ac = snapshot["blocks"]["ac"]["raw_words"]
    pv = snapshot["blocks"]["pv"]["raw_words"]
    ac[0x048F - 0x0480] = _i16(inverter_phases[0])
    ac[0x049A - 0x0480] = _i16(inverter_phases[1])
    ac[0x04A5 - 0x0480] = _i16(inverter_phases[2])
    ac[0x0493 - 0x0480] = _i16(pcc_phases[0])
    ac[0x049E - 0x0480] = _i16(pcc_phases[1])
    ac[0x04A9 - 0x0480] = _i16(pcc_phases[2])
    snapshot["blocks"]["load_l1"]["raw_words"] = [_i16(load_phases[0])]
    snapshot["blocks"]["load_l2"]["raw_words"] = [_i16(load_phases[1])]
    snapshot["blocks"]["load_l3"]["raw_words"] = [_i16(load_phases[2])]
    pv[0x0586 - 0x0584] = _u16(pv1)
    pv[0x0589 - 0x0584] = _u16(pv2)
    return snapshot


def test_phase10c_analytical_one_hour_directional_reference():
    positive = segment_directional_energy_wh(100.0, 100.0, 3600.0)
    assert positive["positive_wh"] == pytest.approx(100.0, abs=1e-12)
    assert positive["negative_wh"] == 0.0
    assert positive["net_wh"] == pytest.approx(100.0, abs=1e-12)

    negative = segment_directional_energy_wh(-100.0, -100.0, 3600.0)
    assert negative["positive_wh"] == 0.0
    assert negative["negative_wh"] == pytest.approx(100.0, abs=1e-12)
    assert negative["net_wh"] == pytest.approx(-100.0, abs=1e-12)

    zero = segment_directional_energy_wh(0.0, 0.0, 3600.0)
    assert zero == {"positive_wh": 0.0, "negative_wh": 0.0, "net_wh": 0.0}

    # +100 W for 30 min followed by -100 W for 30 min with an instantaneous
    # transition: E+ = 50 Wh, E- magnitude = 50 Wh, net = 0 Wh.
    first = segment_directional_energy_wh(100.0, 100.0, 1800.0)
    second = segment_directional_energy_wh(-100.0, -100.0, 1800.0)
    positive_wh = first["positive_wh"] + second["positive_wh"]
    negative_wh = first["negative_wh"] + second["negative_wh"]
    net_wh = first["net_wh"] + second["net_wh"]
    assert positive_wh == pytest.approx(50.0, abs=1e-12)
    assert negative_wh == pytest.approx(50.0, abs=1e-12)
    assert net_wh == pytest.approx(0.0, abs=1e-12)

    # API sign contract: positive_kwh >= 0, negative_kwh <= 0,
    # net_kwh == positive_kwh + negative_kwh.
    kwh = directional_kwh_from_counter_totals(
        positive_wh, negative_wh)
    assert kwh["positive_kwh"] == pytest.approx(0.05, abs=1e-12)
    assert kwh["negative_kwh"] == pytest.approx(-0.05, abs=1e-12)
    assert kwh["net_kwh"] == pytest.approx(0.0, abs=1e-12)
    assert kwh["positive_kwh"] >= 0
    assert kwh["negative_kwh"] <= 0
    assert kwh["net_kwh"] == pytest.approx(
        kwh["positive_kwh"] + kwh["negative_kwh"], abs=1e-12)


def test_phase10c_integrator_exact_one_hour_constant_power():
    # 5 s cadence stays at the documented gap limit, so no gap is bridged.
    for power, positive_channel, negative_channel in (
        (100.0, "integrated_battery_charge_wh",
         "integrated_battery_discharge_wh"),
        (-100.0, "integrated_battery_discharge_wh",
         "integrated_battery_charge_wh"),
    ):
        integrator = EnergyIntegrator(device_id="inverter_home")
        for index in range(721):
            at = BASE + timedelta(seconds=index * 5)
            integrator.ingest(
                _snapshot(index + 1, at, battery_power=power), [], at)
        assert integrator.counters[positive_channel]["value_wh"] == \
            pytest.approx(100.0, abs=1e-9)
        assert integrator.counters[negative_channel]["value_wh"] == \
            pytest.approx(0.0, abs=1e-12)
        assert integrator.counters["integrated_battery_net_wh"]["value_wh"] == \
            pytest.approx(power, abs=1e-9)


def test_phase10c_all_energy_channels_directional_and_phase_independence():
    integrator = EnergyIntegrator(device_id="inverter_home")
    start = BASE
    first = _all_channel_snapshot(1, start)
    second = _all_channel_snapshot(
        2, start + timedelta(seconds=4),
        battery=-100.0, inverter=-100.0,
        inverter_phases=(-30.0, -20.0, -10.0),
        pcc=-80.0, pcc_phases=(-20.0, -30.0, -30.0),
        load=-60.0, load_phases=(-20.0, -20.0, -20.0),
        pv1=20.0, pv2=100.0)
    integrator.ingest(first, [], start)
    integrator.ingest(second, [], start + timedelta(seconds=4))
    counters = integrator.counters

    def expected_triangle(magnitude):
        return 0.5 * magnitude * 2.0 / 3600.0

    # Signed channels +100 W -> -100 W over 4 s: equal positive/negative
    # triangle areas and exactly zero net.
    for positive_name, negative_name, net_name, magnitude in (
        ("integrated_battery_charge_wh",
         "integrated_battery_discharge_wh", "integrated_battery_net_wh",
         100.0),
        ("integrated_inverter_ac_positive_wh",
         "integrated_inverter_ac_negative_wh", "integrated_inverter_ac_wh",
         100.0),
        ("integrated_pcc_export_wh", "integrated_pcc_import_wh",
         "integrated_pcc_net_wh", 80.0),
        ("integrated_load_positive_wh", "integrated_load_negative_wh",
         "integrated_load_wh", 60.0),
    ):
        assert counters[positive_name]["value_wh"] == \
            pytest.approx(expected_triangle(magnitude), abs=1e-12), positive_name
        assert counters[negative_name]["value_wh"] == \
            pytest.approx(expected_triangle(magnitude), abs=1e-12), negative_name
        assert counters[net_name]["value_wh"] == pytest.approx(0.0, abs=1e-12)

    # Independent phase counters: each follows its own reported phase power.
    # Total 100 W -> -100 W is independent of phases 30/20/10 -> -30/-20/-10.
    for phase, magnitude in (("l1", 30.0), ("l2", 20.0), ("l3", 10.0)):
        assert counters[
            f"integrated_inverter_ac_{phase}_positive_wh"]["value_wh"] == \
            pytest.approx(expected_triangle(magnitude), abs=1e-12)
        assert counters[
            f"integrated_inverter_ac_{phase}_negative_wh"]["value_wh"] == \
            pytest.approx(expected_triangle(magnitude), abs=1e-12)
        pcc_magnitude = {"l1": 20.0, "l2": 30.0, "l3": 30.0}[phase]
        assert counters[
            f"integrated_pcc_{phase}_positive_wh"]["value_wh"] == \
            pytest.approx(expected_triangle(pcc_magnitude), abs=1e-12)
        assert counters[
            f"integrated_load_{phase}_positive_wh"]["value_wh"] == \
            pytest.approx(expected_triangle(20.0), abs=1e-12)
    phase_positive_sum = sum(
        counters[f"integrated_inverter_ac_{phase}_positive_wh"]["value_wh"]
        for phase in ("l1", "l2", "l3"))
    assert counters["integrated_inverter_ac_positive_wh"]["value_wh"] == \
        pytest.approx(expected_triangle(100.0), abs=1e-12)
    assert not pytest.approx(phase_positive_sum) == \
        counters["integrated_inverter_ac_positive_wh"]["value_wh"]

    # Unsigned PV channels integrate ascending reported power only; negative
    # counters remain exactly zero and PV total follows reported pv1+pv2.
    assert counters["integrated_pv1_positive_wh"]["value_wh"] == \
        pytest.approx(0.5 * (100.0 + 20.0) * 4.0 / 3600.0, abs=1e-12)
    assert counters["integrated_pv2_positive_wh"]["value_wh"] == \
        pytest.approx(0.5 * (50.0 + 100.0) * 4.0 / 3600.0, abs=1e-12)
    assert counters["integrated_pv_positive_wh"]["value_wh"] == \
        pytest.approx(0.5 * (150.0 + 120.0) * 4.0 / 3600.0, abs=1e-12)
    for name in ("integrated_pv1_negative_wh", "integrated_pv2_negative_wh",
                 "integrated_pv_negative_wh"):
        assert counters[name]["value_wh"] == 0.0

    # PCU directional channels use the same exact piecewise-linear policy.
    pcu = EnergyIntegrator(device_id="inverter_home")
    pcu.record_pcu_module_sample(
        1, 100.0, captured_at=start, valid=True, max_gap_s=5.0)
    pcu.record_pcu_module_sample(
        1, -100.0, captured_at=start + timedelta(seconds=4),
        valid=True, max_gap_s=5.0)
    assert pcu.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(expected_triangle(100.0), abs=1e-12)
    assert pcu.counters["integrated_pcu_1_lv_discharge_wh"]["value_wh"] == \
        pytest.approx(expected_triangle(100.0), abs=1e-12)
    assert pcu.counters["integrated_pcu_1_lv_net_wh"]["value_wh"] == \
        pytest.approx(0.0, abs=1e-12)


def test_phase10c_cross_minute_zero_crossing_and_partial_coverage():
    integrator = EnergyIntegrator(device_id="inverter_home")
    start = datetime(2026, 12, 26, 12, 0, 58, tzinfo=timezone.utc)
    end = start + timedelta(seconds=4)  # crosses 12:01:00 at midpoint
    completed = []
    completed.extend(integrator.ingest(
        _snapshot(1, start, battery_power=100.0), [], start)[0])
    completed.extend(integrator.ingest(
        _snapshot(2, end, battery_power=-100.0), [], end)[0])
    completed.extend(integrator.flush())
    expected_each = 0.5 * 100.0 * 2.0 / 3600.0
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(expected_each, abs=1e-12)
    assert integrator.counters["integrated_battery_discharge_wh"]["value_wh"] == \
        pytest.approx(expected_each, abs=1e-12)
    assert integrator.counters["integrated_battery_net_wh"]["value_wh"] == \
        pytest.approx(0.0, abs=1e-12)
    charge = next(
        row for row in completed
        if row["channel"] == "integrated_battery_charge_wh" and
        row["delta_start_at"] == start.isoformat() and
        row["delta_wh"] > 0)
    discharge = next(
        row for row in completed
        if row["channel"] == "integrated_battery_discharge_wh" and
        row["delta_start_at"] == (start + timedelta(seconds=2)).isoformat())
    assert charge["delta_start_at"] == start.isoformat()
    assert charge["delta_end_at"] == (start + timedelta(seconds=2)).isoformat()
    assert charge["delta_wh"] == pytest.approx(expected_each, abs=1e-12)
    assert charge["covered_seconds"] == pytest.approx(2.0)
    assert discharge["delta_start_at"] == (start + timedelta(seconds=2)).isoformat()
    assert discharge["delta_end_at"] == end.isoformat()
    assert discharge["delta_wh"] == pytest.approx(expected_each, abs=1e-12)
    assert discharge["covered_seconds"] == pytest.approx(2.0)

    # Partial summary chunks below 80 % source coverage are excluded, not
    # silently scaled or treated as exact; >= 80 % remains explicitly partial.
    window_start = BASE
    window_end = BASE + timedelta(seconds=60)
    low = _sample(
        "integrated_battery_charge_wh", window_start, window_end, 10.0,
        covered=30.0, quality="partial", gap_count=1, sample_count=30)
    low_result = accumulate_energy_samples(
        [low], ["integrated_battery_charge_wh"], window_start, window_end)
    assert low_result["available"] is False
    assert any("partial_bucket_coverage_below_quality_threshold" in
               str(item.get("reason")) for item in low_result["exclusions"])
    high = _sample(
        "integrated_battery_charge_wh", window_start, window_end, 10.0,
        covered=50.0, quality="partial", gap_count=1, sample_count=50)
    high_result = accumulate_energy_samples(
        [high], ["integrated_battery_charge_wh"], window_start, window_end)
    assert high_result["available"] is True
    assert high_result["deltas"]["integrated_battery_charge_wh"] == \
        pytest.approx(10.0)
    assert high_result["coverage_fraction_raw"] == pytest.approx(50.0 / 60.0)


def test_phase10c_cross_minute_rollback_resets_watermark_for_new_timeline():
    integrator = EnergyIntegrator(device_id="inverter_home")
    old_start = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    old_end = old_start + timedelta(seconds=2)
    jump = datetime(2026, 12, 26, 12, 2, 0, tzinfo=timezone.utc)
    new_start = datetime(2026, 12, 26, 11, 59, 0, tzinfo=timezone.utc)
    new_end = new_start + timedelta(seconds=2)
    rows = []
    for sequence, at in (
        (1, old_start), (2, old_end), (3, jump),
        (4, new_start), (5, new_end),
    ):
        completed, _ = integrator.ingest(
            _snapshot(sequence, at, battery_power=100.0), [], at)
        rows.extend(completed)
    # Old timeline integrated [12:00:00, 12:00:02] = 2 s.  The 2-minute gap
    # is not bridged.  Cross-minute rollback finalizes/tombstones old rows and
    # clears the stale future watermark, so the disjoint earlier unseen
    # timeline [11:59:00, 11:59:02] contributes another exact 2 s.
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(100.0 * 4.0 / 3600.0, abs=1e-12)
    assert integrator.counters["integrated_battery_discharge_wh"]["value_wh"] == 0.0
    rows.extend(integrator.flush())
    keys = [(row["bucket_start"], row["channel"]) for row in rows]
    assert len(keys) == len(set(keys))
    # Both exact timeline intervals are represented once, with no negative
    # energy or duplicate bucket rows.
    charge_rows = {}
    for row in rows:
        if row["channel"] != "integrated_battery_charge_wh":
            continue
        if row["delta_wh"] > 0:
            charge_rows[row["delta_start_at"]] = row
    assert charge_rows[old_start.isoformat()]["delta_wh"] == \
        pytest.approx(100.0 * 2.0 / 3600.0, abs=1e-12)
    assert charge_rows[new_start.isoformat()]["delta_wh"] == \
        pytest.approx(100.0 * 2.0 / 3600.0, abs=1e-12)


def test_phase10c_pcu_rollback_overlap_union_coverage():
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    pcu = EnergyIntegrator(device_id="inverter_home")
    for second, power in ((0, 100.0), (2, 100.0), (1, 100.0), (3, 100.0)):
        pcu.record_pcu_module_sample(
            1, power, captured_at=start + timedelta(seconds=second),
            valid=True, max_gap_s=5.0)
    # Union coverage is [0,3] exactly 3 s; the out-of-order [1,2] replay
    # neither drops later time nor double counts the overlap.
    assert pcu.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(100.0 * 3.0 / 3600.0, abs=1e-12)
    assert pcu.counters["integrated_pcu_1_lv_net_wh"]["value_wh"] == \
        pytest.approx(100.0 * 3.0 / 3600.0, abs=1e-12)
    rows = {row["channel"]: row for row in pcu.flush()}
    charge = rows["integrated_pcu_1_lv_charge_wh"]
    assert charge["covered_seconds"] == pytest.approx(3.0)
    assert charge["quality_details"]["reset_count"] >= 1
    assert charge["gap_count"] >= 1


def test_phase10c_overlapping_summary_windows_are_integrity_error():
    minute = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    first = _sample(
        "integrated_battery_charge_wh", minute,
        minute + timedelta(seconds=30), 10.0,
        covered=30.0, sample_count=30)
    overlapping = _sample(
        "integrated_battery_charge_wh", minute + timedelta(seconds=20),
        minute + timedelta(seconds=50), 10.0,
        covered=30.0, sample_count=30)
    result = accumulate_energy_samples(
        [first, overlapping], ["integrated_battery_charge_wh"],
        minute, minute + timedelta(seconds=60))
    assert result["available"] is False
    assert any("overlapping_exact_chunks" in str(error)
               for error in result["integrity_errors"])
    assert result["reason"].startswith("integrity_error:")


def test_phase10c_recorder_rollback_overlap_union_coverage(tmp_path):
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history-rollback.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
    try:
        for sequence, second in ((1, 0), (2, 2), (3, 1), (4, 3)):
            at = BASE + timedelta(seconds=second)
            recorder.record_snapshot(
                _snapshot(sequence, at, battery_power=100.0))
        rows = recorder.db.execute(
            """SELECT name, value_wh, last_sample_at, last_source_value
               FROM recording_energy_state WHERE device_id=?""",
            ("inverter_home",)).fetchall()
        state = {row["name"]: row for row in rows}
        # Union coverage is exactly [0,3] = 3 s; rollback [1] must neither
        # suppress the following forward integration nor double count [1,2].
        for name in ("integrated_battery_charge_wh",
                     "integrated_battery_net_wh"):
            assert state[name]["value_wh"] == \
                pytest.approx(100.0 * 3.0 / 3600.0, abs=1e-12), name
            assert state[name]["last_sample_at"] == \
                (BASE + timedelta(seconds=3)).isoformat()
            assert state[name]["last_source_value"] == pytest.approx(100.0)
        assert state["integrated_battery_discharge_wh"]["value_wh"] == 0.0
    finally:
        recorder.close()


def test_phase10c_fully_covered_replay_does_not_double_count_normal_or_pcu():
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    normal = EnergyIntegrator(device_id="inverter_home")
    pcu = EnergyIntegrator(device_id="inverter_home")
    for sequence, (second, power) in enumerate(
            ((0, 100.0), (2, 100.0), (1, 100.0), (1.5, 100.0), (3, 100.0)),
            start=1):
        at = start + timedelta(seconds=second)
        normal.ingest(
            _snapshot(sequence, at, battery_power=power), [], at)
        pcu.record_pcu_module_sample(
            1, power, captured_at=at, valid=True, max_gap_s=5.0)
    expected = 100.0 * 3.0 / 3600.0
    assert normal.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(expected, abs=1e-12)
    assert normal.counters["integrated_battery_net_wh"]["value_wh"] == \
        pytest.approx(expected, abs=1e-12)
    assert pcu.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(expected, abs=1e-12)
    assert pcu.counters["integrated_pcu_1_lv_net_wh"]["value_wh"] == \
        pytest.approx(expected, abs=1e-12)


def test_phase10c_rollback_clipping_zero_crossing_matches_piecewise_reference():
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    integrator = EnergyIntegrator(device_id="inverter_home")
    for sequence, (second, power) in enumerate(
            ((0, 100.0), (2, -100.0), (1, 0.0), (3, -100.0)), start=1):
        at = start + timedelta(seconds=second)
        integrator.ingest(
            _snapshot(sequence, at, battery_power=power), [], at)
    first = segment_directional_energy_wh(100.0, -100.0, 2.0)
    # Forward sample at t=1 (0 W) to t=3 (-100 W) is clipped at the covered
    # watermark t=2, giving interpolated power -50 W over [2,3].
    clipped = segment_directional_energy_wh(-50.0, -100.0, 1.0)
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(first["positive_wh"], abs=1e-12)
    assert integrator.counters["integrated_battery_discharge_wh"]["value_wh"] == \
        pytest.approx(first["negative_wh"] + clipped["negative_wh"],
                      abs=1e-12)
    assert integrator.counters["integrated_battery_net_wh"]["value_wh"] == \
        pytest.approx(first["net_wh"] + clipped["net_wh"], abs=1e-12)
