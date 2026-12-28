"""Phase 8.2B WP-04 energy accounting and MI-02/03/04/06 regression tests.

All fixtures are synthetic and isolated in temporary directories; no real
serial port, gateway, inverter, production database, network or service is
touched.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest

from ari_sofar.energy_accounting import (
    DIRECTIONAL_DEFINITION, accumulate_energy_samples,
    directional_kwh_from_counter_totals, directional_metadata,
    prepare_channel_records, segment_directional_energy_wh,
    source_convention,
)
from ari_sofar.local_acquisition.ram_first import (
    ENERGY_CHECKPOINT_SCHEMA_V1, ENERGY_CHECKPOINT_SCHEMA_V2,
    EnergyIntegrator, SummaryStore, load_energy_checkpoint,
)
from ari_sofar.local_acquisition.recorder import (
    BLOCK_FIELDS, LocalAcquisitionRecorder,
)
from ari_sofar.web.energy_balance import (
    combine_power, compute_energy_balance, extract_inverter_power,
    extract_pcu_modules, summarize_soc_samples,
)

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, _owner, _write_local_config,
)

ROOT = Path(__file__).parents[1]

def _ascii_words(text):
    data = text.encode("ascii").ljust(20, b"\x00")[:20]
    return [(data[index] << 8) | data[index + 1]
            for index in range(0, 20, 2)]

BASE = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _snapshot(sequence, generated, *, battery_power=100.0,
              battery_fresh=True, inverter_power=None, pcc_power=None,
              load_power=None, pv_power=None, pcu_selector=None,
              pcu_selector_check=None, pcu_selector_block_override=None):
    def i16(value):
        return int(round(value / 10.0)) & 0xFFFF

    ac = [0] * 62
    ac[0:4] = [0xFFFF] * 4
    if inverter_power is not None:
        ac[5] = i16(inverter_power)
    if pcc_power is not None:
        ac[8] = i16(pcc_power)
    pv = [0] * 6
    if pv_power is not None:
        pv[2] = int(round(pv_power / 10.0)) & 0xFFFF
        pv[5] = 0
    battery = [4000, 26, i16(battery_power), 7, 70, 99] \
        if battery_fresh else None
    load = [i16(load_power if load_power is not None else 0.0)]
    blocks = {
        "battery": {
            "name": "battery", "address": 0x0604, "count": 6,
            "outcome": "success" if battery_fresh else "stale",
            "fresh": bool(battery_fresh), "raw_words": battery,
            "request_started_at": generated.isoformat() if battery_fresh else None,
            "response_received_at": generated.isoformat() if battery_fresh else None,
            "observed_sequence": sequence,
        },
        "ac": {
            "name": "ac", "address": 0x0480, "count": 62,
            "outcome": "success", "fresh": True, "raw_words": ac,
            "request_started_at": generated.isoformat(),
            "response_received_at": generated.isoformat(),
            "observed_sequence": sequence,
        },
        "pv": {
            "name": "pv", "address": 0x0584, "count": 6,
            "outcome": "success", "fresh": True, "raw_words": pv,
            "request_started_at": generated.isoformat(),
            "response_received_at": generated.isoformat(),
            "observed_sequence": sequence,
        },
        "load_total": {
            "name": "load_total", "address": 0x0504, "count": 1,
            "outcome": "success", "fresh": True, "raw_words": load,
            "request_started_at": generated.isoformat(),
            "response_received_at": generated.isoformat(),
            "observed_sequence": sequence,
        },
        "load_l1": {"name": "load_l1", "address": 0x050C, "count": 1,
                    "outcome": "success", "fresh": True, "raw_words": [0],
                    "request_started_at": generated.isoformat(),
                    "response_received_at": generated.isoformat(),
                    "observed_sequence": sequence},
        "load_l2": {"name": "load_l2", "address": 0x0514, "count": 1,
                    "outcome": "success", "fresh": True, "raw_words": [0],
                    "request_started_at": generated.isoformat(),
                    "response_received_at": generated.isoformat(),
                    "observed_sequence": sequence},
        "load_l3": {"name": "load_l3", "address": 0x051C, "count": 1,
                    "outcome": "success", "fresh": True, "raw_words": [0],
                    "request_started_at": generated.isoformat(),
                    "response_received_at": generated.isoformat(),
                    "observed_sequence": sequence},
    }
    if pcu_selector is not None:
        check = pcu_selector_check or {"consistent": True}
        blocks["pcu_selector"] = {
            "name": "pcu_selector", "address": 0x6044, "count": 1,
            "outcome": "success", "fresh": True,
            "raw_words": [int(pcu_selector)],
            "request_started_at": generated.isoformat(),
            "response_received_at": generated.isoformat(),
            "observed_sequence": sequence,
            "selector_check": check,
        }
        if pcu_selector_block_override is not None:
            blocks["pcu_selector"].update(pcu_selector_block_override)
        blocks["pcu_state_temperature"] = {
            "name": "pcu_state_temperature", "address": 0x6020, "count": 3,
            "outcome": "success", "fresh": True,
            "raw_words": [2, 21, 21],
            "request_started_at": generated.isoformat(),
            "response_received_at": generated.isoformat(),
            "observed_sequence": sequence,
            "selector_check": check,
        }
        blocks["pcu_electrical"] = {
            "name": "pcu_electrical", "address": 0x602C, "count": 4,
            "outcome": "success", "fresh": True,
            "raw_words": [3990, 533, 1, 10],
            "request_started_at": generated.isoformat(),
            "response_received_at": generated.isoformat(),
            "observed_sequence": sequence,
            "selector_check": check,
        }
    return {
        "device_id": "inverter_home", "sequence": sequence,
        "generated_at": generated.isoformat(),
        "cycle_started_at": generated.isoformat(),
        "cycle_completed_at": generated.isoformat(),
        "communication_outcome": "success", "overrun": False,
        "paused_for_ownership": False, "config_digest": "digest",
        "gateway": {"gateway_session_id": "session"},
        "blocks": blocks,
    }


def _sample(name, start, end, delta, *, covered=None, quality="complete",
            gap_count=0, sample_count=60, value=1000.0):
    span = (end - start).total_seconds()
    return {
        "name": name, "recorded_at": start.isoformat(),
        "delta_start_at": start.isoformat(), "delta_end_at": end.isoformat(),
        "delta_wh": delta, "value": value, "first": value, "last": value,
        "covered_seconds": span if covered is None else covered,
        "expected_seconds": 60.0, "gap_count": gap_count,
        "quality": quality, "sample_count": sample_count,
        "fresh": True, "outcome": "success",
    }


# --- numerical policy / MI-02 -------------------------------------------------

def test_segment_exact_zero_crossing_and_units_and_metadata():
    # Linear ramp +100 W -> -100 W over 1 h: positive triangle 25 Wh and
    # negative triangle 25 Wh (a clamped-endpoint trapezoid would be wrong).
    result = segment_directional_energy_wh(100.0, -100.0, 3600.0)
    assert result["positive_wh"] == pytest.approx(25.0, abs=1e-12)
    assert result["negative_wh"] == pytest.approx(25.0, abs=1e-12)
    assert result["net_wh"] == pytest.approx(0.0, abs=1e-12)
    exact = segment_directional_energy_wh(100.0, 100.0, 873.730449)
    assert exact["positive_wh"] == pytest.approx(24.27029025, abs=1e-9)
    assert segment_directional_energy_wh(0.0, 0.0, 60.0)["net_wh"] == 0.0
    with pytest.raises(ValueError):
        segment_directional_energy_wh(-1.0, 1.0, 10.0, signed=False)
    assert DIRECTIONAL_DEFINITION["interval"] == "half_open_[start,end)"
    assert source_convention("battery1_power")["signed"] is True
    assert source_convention("pv1_power")["signed"] is False
    assert source_convention("pcc_active_power_total")[
        "physical_interpretation"] == "pcc_provenance_and_direction_unresolved"
    metadata = directional_metadata("battery1_power")
    assert metadata["source_convention"]["positive_component"] == "battery_charge"
    assert metadata["directional_definition"]["units"].startswith("W*s / 3600 = Wh")
    values = directional_kwh_from_counter_totals(1000.0, 250.0)
    assert values["positive_kwh"] == 1.0
    assert values["negative_kwh"] == -0.25
    assert values["net_kwh"] == 0.75


def test_integrator_exact_signed_zero_crossing_and_gap_duplicate_semantics():
    integrator = EnergyIntegrator(device_id="inverter_home")
    # One hour would exceed max gap; use 60 s segments with 2 samples each
    # while exercising exact zero crossing over a 4 s short segment instead.
    # Snapshot 1 at BASE, snapshot 2 4 s later with +100 W -> -100 W ramp: we
    # use block values +100 W then -100 W directly by decoding signed words.
    snaps = [
        (_snapshot(1, BASE, battery_power=100.0), BASE),
        (_snapshot(2, BASE + timedelta(seconds=4), battery_power=-100.0),
         BASE + timedelta(seconds=4)),
    ]
    for snapshot, generated in snaps:
        integrator.ingest(snapshot, [], generated)
    # Linear 100 -> -100 W over 4 s: 2 s positive triangle + 2 s negative.
    expected_each = 0.5 * 100.0 * 2.0 / 3600.0
    counters = integrator.counters
    assert counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(expected_each, abs=1e-12)
    assert counters["integrated_battery_discharge_wh"]["value_wh"] == \
        pytest.approx(expected_each, abs=1e-12)
    assert counters["integrated_battery_net_wh"]["value_wh"] == \
        pytest.approx(0.0, abs=1e-12)
    rows = integrator.flush()
    by_channel = {row["channel"]: row for row in rows}
    charge = by_channel["integrated_battery_charge_wh"]
    discharge = by_channel["integrated_battery_discharge_wh"]
    assert charge["delta_start_at"] == BASE.isoformat()
    assert charge["delta_end_at"] == (BASE + timedelta(seconds=4)).isoformat()
    assert charge["covered_seconds"] == pytest.approx(4.0)
    assert charge["quality"] == "partial"  # only 4 s of a 60 s minute
    assert discharge["delta_wh"] == pytest.approx(expected_each)
    # Repeated same sequence and same measurement timestamp create no energy.
    integrator2 = EnergyIntegrator(device_id="inverter_home")
    s1 = _snapshot(1, BASE, battery_power=100.0)
    integrator2.ingest(s1, [], BASE)
    integrator2.ingest(s1, [], BASE)
    after_repeat = integrator2.counters["integrated_battery_charge_wh"]["value_wh"]
    assert after_repeat == 0.0
    # Same timestamp with same sequence is rejected; a new sequence at the
    # same measurement timestamp is classified duplicate (no energy).
    integrator2.ingest(_snapshot(2, BASE, battery_power=100.0), [], BASE)
    assert integrator2.counters["integrated_battery_charge_wh"]["value_wh"] == 0.0
    # Conflicting same timestamp does not overwrite or create energy.
    integrator2.ingest(
        _snapshot(3, BASE, battery_power=-100.0), [], BASE)
    row_map = {row["channel"]: row for row in integrator2.flush()}
    assert row_map["integrated_battery_charge_wh"]["delta_wh"] == 0.0
    details = row_map["integrated_battery_charge_wh"]["quality_details"]
    assert details["duplicates"] >= 1 and details["conflicts"] >= 1


def test_integrator_missing_source_breaks_continuity_and_pcu_sparse_coverage():
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = BASE
    integrator.ingest(_snapshot(1, t0, battery_power=100.0), [], t0)
    t1 = t0 + timedelta(seconds=2)
    integrator.ingest(_snapshot(2, t1, battery_power=100.0), [], t1)
    # Stale/missing battery source at t=3..: no covered interval, gap recorded.
    t2 = t0 + timedelta(seconds=3)
    integrator.ingest(
        _snapshot(3, t2, battery_fresh=False), [], t2)
    t3 = t0 + timedelta(seconds=10)
    integrator.ingest(_snapshot(4, t3, battery_power=100.0), [], t3)
    t4 = t0 + timedelta(seconds=12)
    integrator.ingest(_snapshot(5, t4, battery_power=100.0), [], t4)
    rows = {row["channel"]: row for row in integrator.flush()}
    battery = rows["integrated_battery_charge_wh"]
    # Only t0->t1 (2 s) and t3->t4 (2 s) integrate; missing t1->t3 excluded.
    assert battery["delta_wh"] == pytest.approx(100.0 * 4.0 / 3600.0)
    assert battery["covered_seconds"] == pytest.approx(4.0)
    assert battery["gap_count"] >= 1
    assert battery["quality"] == "partial"
    # PCU coverage is capture-driven, never incremented by repeated snapshots.
    pcu = EnergyIntegrator(device_id="inverter_home")
    dual_snapshot = _snapshot(1, t0)
    dual_snapshot["pcu_dual"] = {
        "enabled": True,
        "modules": {"1": {"data": {"identity": {}}}, "2": {"data": {"identity": {}}}},
    }
    for index in range(1, 11):
        generated = t0 + timedelta(seconds=index)
        snap = json.loads(json.dumps(dual_snapshot))
        snap["sequence"] = index
        snap["generated_at"] = generated.isoformat()
        pcu.ingest(snap, [], generated)
    pcu_rows = {row["channel"]: row for row in pcu.flush()}
    pcu_charge = pcu_rows["integrated_pcu_1_lv_charge_wh"]
    assert pcu_charge["sample_count"] == 0
    assert pcu_charge["covered_seconds"] == 0.0
    assert pcu_charge["quality"] == "missing"
    # Actual captures integrate only genuine capture intervals and exact signs.
    pcu.record_pcu_module_sample(
        1, 100.0, captured_at=t0, valid=True, max_gap_s=65.0)
    pcu.record_pcu_module_sample(
        1, -100.0, captured_at=t0 + timedelta(seconds=4),
        valid=True, max_gap_s=65.0)
    expected_each = 0.5 * 100.0 * 2.0 / 3600.0
    assert pcu.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(expected_each)
    assert pcu.counters["integrated_pcu_1_lv_discharge_wh"]["value_wh"] == \
        pytest.approx(expected_each)
    assert pcu.counters["integrated_pcu_1_lv_net_wh"]["value_wh"] == \
        pytest.approx(0.0, abs=1e-12)
    # Repeating the same cached capture timestamp adds nothing.
    pcu.record_pcu_module_sample(
        1, -100.0, captured_at=t0 + timedelta(seconds=4),
        valid=True, max_gap_s=65.0)
    assert pcu.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(expected_each)
    # A capture beyond max gap is not bridged.
    pcu.record_pcu_module_sample(
        1, 100.0, captured_at=t0 + timedelta(seconds=100),
        valid=True, max_gap_s=65.0)
    assert pcu.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(expected_each)


def test_pcu_sparse_capture_interval_across_minute_boundary_is_preserved(
        tmp_path):
    """A PCU capture tail crossing UTC minutes is finalized after sealing."""
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = BASE + timedelta(seconds=30)
    t1 = BASE + timedelta(seconds=90)
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=t0, valid=True, max_gap_s=90.0)
    snap1 = _snapshot(1, BASE + timedelta(seconds=40))
    snap1["pcu_dual"] = {
        "enabled": True,
        "modules": {"1": {"data": {"identity": {}}}},
    }
    integrator.ingest(snap1, [], BASE + timedelta(seconds=40))
    # Crossing the minute boundary before the next sparse capture must not
    # emit a truncated/partial bucket row without the exact tail interval.
    snap2 = _snapshot(2, BASE + timedelta(seconds=65))
    snap2["pcu_dual"] = snap1["pcu_dual"]
    completed, _ = integrator.ingest(
        snap2, [], BASE + timedelta(seconds=65))
    channel = "integrated_pcu_1_lv_net_wh"
    assert not [row for row in completed
                if row["channel"] == channel and
                row["bucket_start"] == BASE.isoformat()]
    # The next capture seals the first bucket and splits the linear interval
    # exactly at the minute boundary.
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=t1, valid=True, max_gap_s=90.0)
    snap3 = _snapshot(3, BASE + timedelta(seconds=95))
    snap3["pcu_dual"] = snap1["pcu_dual"]
    completed2, _ = integrator.ingest(
        snap3, [], BASE + timedelta(seconds=95))
    rows = [row for row in completed2
            if row["channel"] == channel and
            row["bucket_start"] == BASE.isoformat()]
    assert len(rows) == 1
    row = rows[0]
    assert row["delta_start_at"] == t0.isoformat()
    assert row["delta_end_at"] == (BASE + timedelta(minutes=1)).isoformat()
    assert row["delta_wh"] == pytest.approx(100.0 * 30.0 / 3600.0)
    assert row["covered_seconds"] == pytest.approx(30.0)
    assert row["gap_count"] == 0
    store = SummaryStore(
        tmp_path / "summaries.sqlite3", device_id="inverter_home")
    try:
        store.write_minute([row])
        query = store.query(
            start=BASE, end=BASE + timedelta(minutes=1),
            channels=[channel], limit=10, after=None)
        acc = accumulate_energy_samples(
            query["samples"], [channel],
            BASE, BASE + timedelta(minutes=1),
            require_coverage_fraction=0.5)
        assert acc["available"] is True
        assert acc["deltas"][channel] == pytest.approx(
            100.0 * 30.0 / 3600.0)
        assert acc["coverage_fraction_raw"] == pytest.approx(0.5)
    finally:
        store.close()


def test_pcu_staggered_module_sealing_emits_each_channel_once(tmp_path):
    """Sealing module 1 before module 2 must not replace module 1 with missing."""
    integrator = EnergyIntegrator(device_id="inverter_home")
    dual = {
        "enabled": True,
        "modules": {
            "1": {"data": {"identity": {}}},
            "2": {"data": {"identity": {}}},
        },
    }
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=BASE + timedelta(seconds=30), valid=True,
        max_gap_s=90.0)
    integrator.record_pcu_module_sample(
        2, 50.0, captured_at=BASE + timedelta(seconds=45), valid=True,
        max_gap_s=90.0)
    snap1 = _snapshot(1, BASE + timedelta(seconds=50))
    snap1["pcu_dual"] = dual
    integrator.ingest(snap1, [], BASE + timedelta(seconds=50))
    snap2 = _snapshot(2, BASE + timedelta(seconds=65))
    snap2["pcu_dual"] = dual
    integrator.ingest(snap2, [], BASE + timedelta(seconds=65))

    # Module 1 seals the 12:00 bucket first.
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=BASE + timedelta(seconds=80), valid=True,
        max_gap_s=90.0)
    snap3 = _snapshot(3, BASE + timedelta(seconds=85))
    snap3["pcu_dual"] = dual
    completed1, _ = integrator.ingest(
        snap3, [], BASE + timedelta(seconds=85))
    first_bucket_rows = [
        row for row in completed1
        if row["bucket_start"] == BASE.isoformat() and
        row["channel"].startswith("integrated_pcu_")]
    assert {row["channel"] for row in first_bucket_rows} == {
        "integrated_pcu_1_lv_charge_wh",
        "integrated_pcu_1_lv_discharge_wh",
        "integrated_pcu_1_lv_net_wh",
    }

    # Module 2 seals the same bucket later; already-finalized module 1 rows
    # must not be re-emitted as missing/duplicate.
    integrator.record_pcu_module_sample(
        2, 50.0, captured_at=BASE + timedelta(seconds=105), valid=True,
        max_gap_s=90.0)
    snap4 = _snapshot(4, BASE + timedelta(seconds=110))
    snap4["pcu_dual"] = dual
    completed2, _ = integrator.ingest(
        snap4, [], BASE + timedelta(seconds=110))
    second_bucket_rows = [
        row for row in completed2
        if row["bucket_start"] == BASE.isoformat() and
        row["channel"].startswith("integrated_pcu_")]
    assert {row["channel"] for row in second_bucket_rows} == {
        "integrated_pcu_2_lv_charge_wh",
        "integrated_pcu_2_lv_discharge_wh",
        "integrated_pcu_2_lv_net_wh",
    }
    assert all(row["quality"] != "missing" for row in
               first_bucket_rows + second_bucket_rows)
    store = SummaryStore(
        tmp_path / "summaries.sqlite3", device_id="inverter_home")
    try:
        store.write_minute(first_bucket_rows)
        store.write_minute(second_bucket_rows)
        rows = store.db.execute(
            """SELECT channel, quality, delta_wh, covered_seconds
               FROM summary_rows WHERE resolution='minute' AND bucket_start=?
                 AND channel IN ('integrated_pcu_1_lv_net_wh',
                                 'integrated_pcu_2_lv_net_wh')
               ORDER BY channel""",
            (BASE.isoformat(),)).fetchall()
        assert [row["channel"] for row in rows] == [
            "integrated_pcu_1_lv_net_wh",
            "integrated_pcu_2_lv_net_wh",
        ]
        assert all(row["quality"] != "missing" for row in rows)
        assert rows[0]["delta_wh"] == pytest.approx(100.0 * 30.0 / 3600.0)
        assert rows[1]["delta_wh"] == pytest.approx(50.0 * 15.0 / 3600.0)
    finally:
        store.close()


# --- EN-01 / EN-06 summary intervals, legacy rows, trial fixture ---------------

def test_exact_interval_selection_and_trial_873s_reference():
    start = BASE
    end = start + timedelta(seconds=873.730449)
    expected_wh = 100.0 * 873.730449 / 3600.0
    assert expected_wh == pytest.approx(24.27029025, abs=1e-9)
    # Exact synthetic boundary-qualified chunk covering the whole requested
    # interval (constant 100 W).
    exact = _sample("integrated_battery_charge_wh", start, end, expected_wh,
                    covered=873.730449, sample_count=830)
    acc = accumulate_energy_samples([exact], ["integrated_battery_charge_wh"],
                                    start, end)
    assert acc["available"] is True
    assert acc["deltas"]["integrated_battery_charge_wh"] == \
        pytest.approx(expected_wh, rel=1e-12)
    assert acc["valid_integrated_duration_s"] == pytest.approx(873.730449)
    assert acc["coverage_fraction_raw"] == pytest.approx(1.0)
    # Legacy rows (no interval bounds) with the old 24.993 Wh style delta are
    # never reported as exact requested-window energy.
    legacy = {
        "name": "integrated_battery_charge_wh",
        "recorded_at": start.isoformat(),
        "delta_wh": 24.99329486, "covered_seconds": 885.0,
        "quality": "complete", "sample_count": 830,
    }
    legacy_acc = accumulate_energy_samples(
        [legacy], ["integrated_battery_charge_wh"], start, end)
    assert legacy_acc["available"] is False
    assert "legacy" in legacy_acc["reason"]
    assert legacy_acc["legacy_excluded"] == 1
    assert legacy_acc["deltas"]["integrated_battery_charge_wh"] == 0.0
    # Boundary partial chunks are excluded, not proportionally allocated;
    # actual supported interval is reported explicitly.
    before = start - timedelta(seconds=30)
    boundary_sample = _sample(
        "integrated_battery_charge_wh", before,
        start + timedelta(seconds=30),
        100.0 * 60.0 / 3600.0, covered=60.0)
    boundary_acc = accumulate_energy_samples(
        [boundary_sample], ["integrated_battery_charge_wh"], start, end)
    assert boundary_acc["available"] is False
    assert "boundary" in boundary_acc["reason"]
    assert boundary_acc["boundary_excluded_count"] == 1
    assert boundary_acc["valid_integrated_duration_s"] == 0.0
    assert boundary_acc["boundary_excluded_duration_s"] == pytest.approx(30.0)
    # Mixed boundary + exact: exact chunk inside still returns exact energy and
    # exposes actual supported interval; boundary excluded explicitly.
    mixed = accumulate_energy_samples(
        [boundary_sample, exact], ["integrated_battery_charge_wh"], start, end)
    assert mixed["available"] is True
    assert mixed["deltas"]["integrated_battery_charge_wh"] == \
        pytest.approx(expected_wh)
    assert mixed["boundary_excluded_count"] == 1
    assert mixed["actual_supported_interval"] == {
        "start": start.isoformat(), "end": end.isoformat()}


def test_coverage_overcoverage_is_integrity_error_not_capped():
    start = BASE
    end = start + timedelta(seconds=60)
    sample = _sample("integrated_battery_charge_wh", start, end, 10.0,
                     covered=120.0, sample_count=120)
    acc = accumulate_energy_samples(
        [sample], ["integrated_battery_charge_wh"], start, end)
    assert acc["available"] is False
    assert "overcoverage" in acc["reason"] or "covered_seconds_exceeds" in acc["reason"]
    assert acc["overcoverage"] is True
    assert acc["coverage_fraction_raw"] > 1.0
    # Missing/stale/invalid rows excluded, never treated as zero energy.
    missing = {
        "name": "integrated_battery_charge_wh",
        "recorded_at": start.isoformat(),
        "delta_start_at": None, "delta_end_at": None,
        "delta_wh": None, "value": None, "quality": "summary_missing",
        "sample_count": 0,
    }
    missing_acc = accumulate_energy_samples(
        [missing], ["integrated_battery_charge_wh"], start, end)
    assert missing_acc["available"] is False
    assert "missing" in missing_acc["reason"]


def test_summary_store_migration_and_merge_idempotency_and_rollups(tmp_path):
    path = tmp_path / "summaries.sqlite3"
    legacy_db = sqlite3.connect(path)
    legacy_db.executescript("""
    CREATE TABLE summary_rows(
      summary_id INTEGER PRIMARY KEY AUTOINCREMENT,
      device_id TEXT NOT NULL, resolution TEXT NOT NULL,
      bucket_start TEXT NOT NULL, channel TEXT NOT NULL, unit TEXT NOT NULL,
      value REAL, min_value REAL, max_value REAL, first_value REAL,
      last_value REAL, sample_count INTEGER NOT NULL,
      covered_seconds REAL NOT NULL, expected_seconds REAL NOT NULL,
      gap_count INTEGER NOT NULL, quality TEXT NOT NULL, delta_wh REAL,
      first_seen_at TEXT, last_seen_at TEXT,
      UNIQUE(device_id, resolution, bucket_start, channel)
    );
    INSERT INTO summary_rows(
      device_id,resolution,bucket_start,channel,unit,value,sample_count,
      covered_seconds,expected_seconds,gap_count,quality,delta_wh)
      VALUES('inverter_home','minute','2026-12-26T13:10:00+00:00',
             'integrated_battery_charge_wh','Wh',2764.0,830,885.0,60.0,0,
             'complete',24.99329486);
    """)
    legacy_db.commit()
    legacy_db.close()
    store = SummaryStore(path, device_id="inverter_home")
    try:
        columns = {row[1] for row in store.db.execute(
            "PRAGMA table_info(summary_rows)").fetchall()}
        assert {"delta_start_at", "delta_end_at", "integration_basis",
                "quality_details", "max_gap_s"} <= columns
        legacy_query = store.query(
            start=datetime(2026, 12, 26, 13, 0, tzinfo=timezone.utc),
            end=datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc),
            channels=["integrated_battery_charge_wh"], limit=10, after=None)
        sample = legacy_query["samples"][0]
        assert sample["legacy_summary_row"] is True
        assert sample["delta_wh"] == pytest.approx(24.99329486)
        legacy_energy = accumulate_energy_samples(
            legacy_query["samples"], ["integrated_battery_charge_wh"],
            datetime(2026, 12, 26, 13, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc))
        assert legacy_energy["available"] is False
        assert "legacy" in legacy_energy["reason"]

        def row(start, end, delta, *, covered=None, quality="complete",
                gaps=0, count=60):
            return {
                "device_id": "inverter_home",
                "bucket_start": start.replace(
                    second=0, microsecond=0).isoformat(),
                "channel": "integrated_battery_charge_wh",
                "unit": "Wh", "value": delta,
                "min_value": delta, "max_value": delta,
                "first_value": delta, "last_value": delta,
                "sample_count": count,
                "covered_seconds": (end - start).total_seconds()
                if covered is None else covered,
                "expected_seconds": 60.0, "gap_count": gaps,
                "quality": quality, "delta_wh": delta,
                "first_seen_at": start.isoformat(),
                "last_seen_at": end.isoformat(),
                "delta_start_at": start.isoformat(),
                "delta_end_at": end.isoformat(),
                "integration_basis": "exact",
                "quality_details": {"max_gap_s": 1.0},
                "max_gap_s": 1.0,
            }
        minute = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)
        first = row(minute, minute + timedelta(seconds=30), 10.0, count=30)
        second = row(minute + timedelta(seconds=35),
                     minute + timedelta(seconds=59), 5.0, count=24,
                     quality="partial")
        store.write_minute([first])
        store.write_minute([second])
        # Idempotent re-write must not double count.
        store.write_minute([second])
        merged = store.db.execute(
            """SELECT * FROM summary_rows WHERE bucket_start=?
               AND channel='integrated_battery_charge_wh'""",
            (minute.isoformat(),)).fetchone()
        assert merged["delta_wh"] == pytest.approx(15.0)
        assert merged["covered_seconds"] == pytest.approx(54.0)
        assert merged["sample_count"] == 54
        assert merged["gap_count"] >= 1
        assert merged["delta_start_at"] == minute.isoformat()
        assert merged["delta_end_at"] == (minute + timedelta(seconds=59)).isoformat()
        # Containment: a subset checkpoint row never overwrites/deletes the
        # more complete summary row; a superset replaces only with more data.
        store.write_minute([first])
        merged2 = store.db.execute(
            """SELECT * FROM summary_rows WHERE bucket_start=?
               AND channel='integrated_battery_charge_wh'""",
            (minute.isoformat(),)).fetchone()
        assert merged2["delta_wh"] == pytest.approx(15.0)

        # Hour rollup expected duration is the full hour: missing minutes
        # break completeness and coverage, not only sum of valid rows.
        hour_start = datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc)
        partial_rows = [
            row(hour_start + timedelta(minutes=m),
                hour_start + timedelta(minutes=m + 1), 1.0)
            for m in range(0, 59)
        ]
        store.write_minute(partial_rows)
        hour = store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='hour'
               AND bucket_start=? AND channel='integrated_battery_charge_wh'""",
            (hour_start.isoformat(),)).fetchone()
        assert hour["expected_seconds"] == 3600.0
        assert hour["gap_count"] >= 1
        assert hour["quality"] == "partial"
        assert hour["covered_seconds"] < 3600.0
    finally:
        store.close()


def test_pagination_over_5000_rows_equal_timestamps_and_out_of_order(tmp_path):
    path = tmp_path / "summaries.sqlite3"
    store = SummaryStore(path, device_id="inverter_home")
    try:
        # 3 channels x 1700 minutes = 5100 rows, inserted out of bucket order
        # so summary_id ordering differs from deterministic bucket ordering.
        start = datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc)
        rows = []
        for bucket_index in range(1700):
            bucket = start + timedelta(minutes=bucket_index)
            for channel in ("integrated_a", "integrated_b", "integrated_c"):
                rows.append((
                    "inverter_home", "minute", bucket.isoformat(), channel,
                    "Wh", 1.0, 1.0, 1.0, 1.0, 1.0, 60, 60.0, 60.0, 0,
                    "complete", 1.0, bucket.isoformat(),
                    (bucket + timedelta(seconds=60)).isoformat(),
                    bucket.isoformat(),
                    (bucket + timedelta(seconds=60)).isoformat(),
                    "exact", "{}", 1.0))
        # Shuffle insertion order deterministically (reverse buckets).
        rows.sort(key=lambda item: (item[2], item[3]), reverse=True)
        store.db.executemany("""INSERT INTO summary_rows(
            device_id,resolution,bucket_start,channel,unit,value,min_value,
            max_value,first_value,last_value,sample_count,covered_seconds,
            expected_seconds,gap_count,quality,delta_wh,first_seen_at,
            last_seen_at,delta_start_at,delta_end_at,integration_basis,
            quality_details,max_gap_s)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
        store.db.commit()
        end = start + timedelta(minutes=1700)
        seen_ids = []
        cursor = None
        pages = 0
        while True:
            result = store.query(
                start=start, end=end,
                channels=["integrated_a", "integrated_b", "integrated_c"],
                limit=5000, after=cursor)
            pages += 1
            samples = result["samples"]
            assert len(samples) <= 5000
            keys = [(s["recorded_at"], s["measurement_id"]) for s in samples]
            assert keys == sorted(keys)
            seen_ids.extend(s["measurement_id"] for s in samples)
            if not result["has_more"]:
                break
            cursor = result["next_after"]
            assert cursor is not None
        assert pages == 2
        assert len(seen_ids) == len(set(seen_ids)) == 5100
    finally:
        store.close()


# --- EN-03 / EN-04 checkpoints and restart ------------------------------------

def test_checkpoint_v2_deep_copy_loader_and_legacy_v1(tmp_path):
    integrator = EnergyIntegrator(
        device_id="inverter_home", checkpoint_interval_s=60.0)
    integrator.ingest(_snapshot(1, BASE, battery_power=100.0), [], BASE)
    integrator.ingest(
        _snapshot(2, BASE + timedelta(seconds=2), battery_power=100.0), [],
        BASE + timedelta(seconds=2))
    checkpoint = integrator.checkpoint()
    assert checkpoint["schema"] == ENERGY_CHECKPOINT_SCHEMA_V2
    assert checkpoint["device_id"] == "inverter_home"
    assert checkpoint["checksum"]
    assert checkpoint["max_uncheckpointed_loss_s"] == 60.0
    frozen = json.loads(json.dumps(checkpoint))
    # Mutating live state must not alias the returned checkpoint payload.
    integrator.counters["integrated_battery_charge_wh"]["value_wh"] = 999.0
    assert checkpoint == frozen
    path = tmp_path / "energy_state.json"
    path.write_text(json.dumps(frozen))
    loaded, recovery = load_energy_checkpoint(path, "inverter_home")
    assert loaded is not None
    assert recovery["status"] == "loaded_v2"
    assert loaded["counters"]["integrated_battery_charge_wh"]["value_wh"] > 0
    # Restored counter keeps cumulative value but continuity is reset so no
    # interval is bridged across downtime.
    restored = EnergyIntegrator(device_id="inverter_home", checkpoint=loaded)
    prior = restored.counters["integrated_battery_charge_wh"]["value_wh"]
    restored.ingest(_snapshot(3, BASE + timedelta(seconds=100),
                              battery_power=100.0), [],
                    BASE + timedelta(seconds=100))
    restored.ingest(_snapshot(4, BASE + timedelta(seconds=102),
                              battery_power=100.0), [],
                    BASE + timedelta(seconds=102))
    assert restored.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(prior + 100.0 * 2.0 / 3600.0)
    # Legacy v1 is accepted preserving counters and recording explicit event.
    legacy_path = tmp_path / "legacy_state.json"
    legacy_path.write_text(json.dumps({
        "schema": ENERGY_CHECKPOINT_SCHEMA_V1,
        "device_id": "inverter_home",
        "updated_at": BASE.isoformat(),
        "counters": {
            "integrated_battery_charge_wh": {
                "value_wh": 42.0,
                "last_sample_at": BASE.isoformat(),
                "last_source_value": 100.0,
                "last_bucket_value": 41.0,
            }
        },
    }))
    legacy_loaded, legacy_recovery = load_energy_checkpoint(
        legacy_path, "inverter_home")
    assert legacy_recovery["status"] == "legacy_v1"
    assert legacy_recovery["event"] == "energy_checkpoint_legacy_loaded"
    assert legacy_recovery["details"]["continuity_reset_on_boot"] is True
    legacy_integrator = EnergyIntegrator(
        device_id="inverter_home", checkpoint=legacy_loaded)
    assert legacy_integrator.legacy_checkpoint_loaded is True
    assert legacy_integrator.counters["integrated_battery_charge_wh"]["value_wh"] == 42.0
    assert legacy_integrator.counters["integrated_battery_charge_wh"]["last_sample_at"] is None
    # Corrupt / checksum-mismatch / newer / wrong-device fail closed explicitly.
    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{not-json")
    bad_loaded, bad_recovery = load_energy_checkpoint(corrupt_path, "inverter_home")
    assert bad_loaded is None and bad_recovery["status"].startswith("corrupt")
    tampered = dict(frozen)
    tampered["counters"] = json.loads(json.dumps(tampered["counters"]))
    tampered["counters"]["integrated_battery_charge_wh"]["value_wh"] = 1.0
    checksum_path = tmp_path / "tampered.json"
    checksum_path.write_text(json.dumps(tampered))
    bad_loaded, bad_recovery = load_energy_checkpoint(checksum_path, "inverter_home")
    assert bad_loaded is None and bad_recovery["status"] == "corrupt_checksum"
    newer_path = tmp_path / "newer.json"
    newer_path.write_text(json.dumps({"schema": "ari_sofar_energy_checkpoint_v99"}))
    bad_loaded, bad_recovery = load_energy_checkpoint(newer_path, "inverter_home")
    assert bad_loaded is None and bad_recovery["status"] == "unsupported_schema"
    wrong_loaded, wrong_recovery = load_energy_checkpoint(path, "labor_home")
    assert wrong_loaded is None and wrong_recovery["status"] == "wrong_device"


def test_clean_same_minute_restart_preserves_energy_once(tmp_path):
    clock = FakeClock(base=BASE)
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        owner.run_cycle()
        for _ in range(10):
            clock.advance(1.0)
            owner.run_cycle()
    finally:
        owner.close()
    first_store = SummaryStore(
        tmp_path / "state" / "summaries.sqlite3", device_id="inverter_home")
    try:
        first_rows = first_store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='minute'
               AND channel='integrated_battery_charge_wh'""").fetchall()
        assert len(first_rows) == 1
        first_delta = float(first_rows[0]["delta_wh"])
        first_covered = float(first_rows[0]["covered_seconds"])
        assert first_delta == pytest.approx(100.0 * 10.0 / 3600.0)
        assert first_covered == pytest.approx(10.0)
    finally:
        first_store.close()
    checkpoint = json.loads(
        (tmp_path / "state" / "energy_state.json").read_text())
    assert checkpoint["schema"] == ENERGY_CHECKPOINT_SCHEMA_V2
    # Restart within the same minute and record more actual samples.
    clock.advance(1.0)
    owner2, _ = _owner(tmp_path, transport, clock)
    try:
        for _ in range(10):
            owner2.run_cycle()
            clock.advance(1.0)
    finally:
        owner2.close()
    final_store = SummaryStore(
        tmp_path / "state" / "summaries.sqlite3", device_id="inverter_home")
    try:
        final_rows = final_store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='minute'
               AND channel='integrated_battery_charge_wh'""").fetchall()
        assert len(final_rows) == 1
        row = final_rows[0]
        # First pre-shutdown 10 s + post-restart 9 integrated seconds
        # (restart continuity reset means the first post sample is baseline).
        assert float(row["delta_wh"]) == pytest.approx(
            100.0 * 19.0 / 3600.0)
        assert float(row["covered_seconds"]) == pytest.approx(19.0)
        assert int(row["gap_count"]) >= 1
        assert row["quality"] == "partial"
    finally:
        final_store.close()


def test_corrupt_checkpoint_runtime_emits_event_and_does_not_bridge(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "energy_state.json").write_text("{corrupt")
    clock = FakeClock(base=BASE)
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    try:
        owner.run_cycle()
        owner.runtime.flush(timeout=2.0)
        status = owner.status()["recording"]
        assert status["energy"]["checkpoint_recovery"]["status"].startswith("corrupt")
        assert "energy_checkpoint_rejected" in status["last_error"]
        events = [event["event"] for event in owner.events(limit=50)["events"]]
        assert "energy_checkpoint_rejected" in events
        assert status["energy"]["counters"]["integrated_battery_charge_wh"]["value_wh"] == 0.0
    finally:
        owner.close()


# --- EN-05 duplicates / value-only / partial gating ---------------------------

def test_energy_balance_rejects_value_only_and_handles_duplicates_and_conflicts():
    start = BASE
    end = start + timedelta(seconds=60)
    inverter = extract_inverter_power({"measurements": []}, end)
    value_only = [{
        "name": "integrated_battery_net_wh",
        "recorded_at": start.isoformat(),
        "value": 123456.0, "quality": "complete",
        "covered_seconds": 60.0, "sample_count": 60,
    }]
    result = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=value_only,
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    battery = result["energy"]["integrated_inverter_battery_net_wh"]
    assert battery["available"] is False
    assert battery["value"] is None
    assert any(item.get("reason") == "value_only_cumulative_not_interval_energy"
               for item in battery["exclusions"])
    # Identical duplicate deduplicated once.
    base_sample = _sample(
        "integrated_battery_net_wh", start, end, 1.0, sample_count=60)
    identical = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=[base_sample, dict(base_sample)],
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    row = identical["energy"]["integrated_inverter_battery_net_wh"]
    assert row["available"] is True
    assert row["value"] == pytest.approx(1.0)
    assert row["duplicate_identical_count"] == 1
    # Conflicting same timestamp is excluded, not silently overwritten.
    conflict_a = _sample(
        "integrated_battery_net_wh", start, end, 1.0, sample_count=60)
    conflict_b = _sample(
        "integrated_battery_net_wh", start, end, 9.0, sample_count=60)
    conflicting = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={},
        energy_history=[conflict_a, conflict_b],
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    row_c = conflicting["energy"]["integrated_inverter_battery_net_wh"]
    assert row_c["available"] is False
    assert row_c["duplicate_conflict_count"] == 2
    assert "conflict" in row_c["reason"]
    # Partial bucket below coverage threshold is gated explicitly.
    partial = _sample(
        "integrated_battery_net_wh", start, end, 5.0,
        covered=10.0, quality="summary_partial", gap_count=1)
    partial_result = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=[partial],
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    row_p = partial_result["energy"]["integrated_inverter_battery_net_wh"]
    assert row_p["available"] is False
    assert any(
        item.get("reason") == "partial_bucket_coverage_below_quality_threshold"
        for item in row_p["exclusions"])


# --- EN-06 / MI-06 common timelines and last-verified merge -------------------

def test_energy_balance_common_timeline_residual_and_pcu_skew_and_mi06():
    start = BASE
    end = start + timedelta(minutes=10)
    requested_end = end + timedelta(seconds=10)
    samples = []
    for minute in range(10):
        t0 = start + timedelta(minutes=minute)
        t1 = t0 + timedelta(minutes=1)
        samples.append(_sample("integrated_battery_net_wh", t0, t1, 10.0))
        samples.append(_sample("integrated_pcu_1_lv_net_wh", t0, t1, 4.0))
        # PCU 2 captures sequentially a few seconds later within same bucket
        # (same summary bucket key, shifted actual integration interval).
        pcu2_sample = _sample(
            "integrated_pcu_2_lv_net_wh", t0 + timedelta(seconds=5),
            t1 + timedelta(seconds=5), 3.0)
        pcu2_sample["recorded_at"] = t0.isoformat()
        samples.append(pcu2_sample)
    inverter = extract_inverter_power({"measurements": []}, requested_end)
    result = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=requested_end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=samples,
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    energy = result["energy"]
    battery = energy["integrated_inverter_battery_net_wh"]
    pcu1 = energy["integrated_pcu_1_lv_net_wh"]
    pcu2 = energy["integrated_pcu_2_lv_net_wh"]
    combined = energy["combined_pcu_lv_net_wh"]
    residual = energy["apparent_energy_residual_wh"]
    assert battery["value"] == pytest.approx(100.0)
    assert pcu1["value"] == pytest.approx(40.0)
    assert pcu2["value"] == pytest.approx(30.0)
    assert combined["available"] is True
    assert combined["value"] == pytest.approx(70.0)
    assert combined["max_observed_capture_skew_s"] == pytest.approx(5.0)
    assert residual["available"] is True
    assert residual["value"] == pytest.approx(30.0)
    assert residual["value"] == pytest.approx(
        battery["value"] - combined["value"])
    assert residual["battery_wh_on_common_timeline"] == pytest.approx(100.0)
    assert residual["combined_pcu_wh_on_common_timeline"] == pytest.approx(70.0)
    assert len(battery["available_intervals"]) == 10
    assert pcu2["actual_supported_interval"]["end"] == \
        (end + timedelta(seconds=5)).isoformat()
    # Incompatible window for PCU2: individual pcu2 still available but
    # combined/residual withheld instead of deriving across windows.
    incompatible = [s for s in samples
                    if not (s["name"] == "integrated_pcu_2_lv_net_wh"
                            and s["recorded_at"] <
                            (start + timedelta(minutes=4)).isoformat())]
    result2 = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=requested_end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=incompatible,
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    assert result2["energy"]["integrated_pcu_2_lv_net_wh"]["available"] is True
    assert result2["energy"]["combined_pcu_lv_net_wh"]["available"] is False
    assert result2["energy"]["apparent_energy_residual_wh"]["available"] is False

    # MI-06: live PCU1 + persisted last-verified PCU2 after restart merges in
    # energy_balance while PCU2 stays last_verified and never combined live.
    snapshot = {
        "pcu_dual": {
            "enabled": True,
            "restoration": {"required": False, "verified": True},
            "modules": {
                "1": {
                    "fresh": True, "captured_at": end.isoformat(),
                    "data": {
                        "identity": {"module_id": 1, "serial_ascii": "ARI-PCU-0001"},
                        "state_temperature": {"state_code": 2},
                        "electrical": {"lv_voltage_v": 53.3, "lv_current_a": 0.1,
                                       "lv_power_w": 40.0},
                        "calculated_lv_vi_w": 5.33,
                    },
                    "raw_blocks": {
                        "identity": {"outcome": "success",
                                     "raw_words": [1] + _ascii_words("ARI-PCU-0001"),
                                     "response_received_at": end.isoformat()},
                        "state_temperature": {"outcome": "success", "raw_words": [2, 21, 21],
                                              "response_received_at": end.isoformat()},
                        "electrical": {"outcome": "success", "raw_words": [3990, 533, 1, 4],
                                       "response_received_at": end.isoformat()},
                    },
                },
            },
        },
        "pcu_dual_last_verified": {
            "module": 2, "selector": 2,
            "transaction_id": "txn-1",
            "captured_at": (end - timedelta(seconds=30)).isoformat(),
            "identity": {"module_id": 2, "serial_ascii": "ARI-PCU-0002",
                         "outcome": "success",
                         "raw_words": [2] + _ascii_words("ARI-PCU-0002"),
                         "response_received_at": (end - timedelta(seconds=30)).isoformat()},
            "state_temperature": {"outcome": "success", "raw_words": [2, 24, 25],
                                  "response_received_at": (end - timedelta(seconds=30)).isoformat()},
            "electrical": {"outcome": "success", "raw_words": [4009, 535, 2, 6],
                           "lv_voltage_v": 53.5, "lv_current_a": 0.2,
                           "lv_power_w": 60.0, "calculated_lv_vi_w": 10.7,
                           "response_received_at": (end - timedelta(seconds=30)).isoformat()},
            "restoration": {"restoration_required": False,
                            "restoration_verified": True},
        },
    }
    modules = extract_pcu_modules(snapshot, {"measurements": []}, end)
    assert modules[1]["fresh"] is True and modules[1]["freshness"] == "live"
    assert modules[2]["fresh"] is False
    assert modules[2]["freshness"] == "last_verified"
    assert modules[2]["source"] == "omarchy_pcu_dual_last_verified"
    assert modules[2]["identity_verified"] is True
    assert modules[2]["low_side_power_w"]["value"] == pytest.approx(60.0)
    combined_power = combine_power(
        {"reported_power_w": {
            "value": 100.0, "available": True, "timestamp": end.isoformat()}},
        modules)
    assert combined_power["combined_pcu_low_side_power_w"]["available"] is False
    assert "module_not_fresh" in combined_power[
        "combined_pcu_low_side_power_w"]["reason"]


# --- MI-03 / MI-04 recorder and ram withholding/units -------------------------

def test_recorder_withholds_pcu_attribution_and_uses_unresolved_capacity_unit(
        tmp_path):
    assert BLOCK_FIELDS["bms_realtime"]["fields"][0][4] == "raw"
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
    try:
        # Inconsistent selector bracket (before [1], after [2]).
        check = {
            "consistent": False, "before_raw": [1], "after_raw": [2],
            "attribution": "withheld", "withheld_reason": "selector_inconsistent",
            "identity_verified": True,
        }
        snapshot = _snapshot(
            1, BASE, pcu_selector=1, pcu_selector_check=check)
        snapshot["blocks"]["bms_realtime"] = {
            "name": "bms_realtime", "address": 0x900E, "count": 8,
            "outcome": "success", "fresh": True,
            "raw_words": [700, 4000, 26, 70, 70, 99, 0, 0],
            "request_started_at": BASE.isoformat(),
            "response_received_at": BASE.isoformat(),
            "observed_sequence": 1,
        }
        recorder.record_snapshot(snapshot)
        history = recorder.query_history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=1)).isoformat(),
            channels=["pcu_selected_lv_power_w", "bms_realtime_capacity"],
            limit=20, include_raw=True)
        by_name = {row["name"]: row for row in history["samples"]}
        pcu = by_name["pcu_selected_lv_power_w"]
        assert pcu["value"] is None
        assert pcu["quality"] == "attribution_withheld"
        assert pcu["outcome"] == "attribution_withheld"
        assert pcu["fresh"] is False
        assert pcu["raw_words"] == [3990, 533, 1, 10]
        capacity = by_name["bms_realtime_capacity"]
        assert capacity["unit"] == "raw"
        assert capacity["value"] == pytest.approx(700.0)
        # Identity-unverified selector attribution also withholds.
        check2 = {
            "consistent": True, "before_raw": [1], "after_raw": [1],
            "attribution": "withheld", "withheld_reason": "identity_unverified",
            "identity_verified": False, "identity_checked": True,
        }
        snapshot2 = _snapshot(
            2, BASE + timedelta(seconds=1), pcu_selector=1,
            pcu_selector_check=check2)
        recorder.record_snapshot(snapshot2)
        history2 = recorder.query_history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=2)).isoformat(),
            channels=["pcu_selected_lv_power_w"], limit=20)
        assert history2["samples"][-1]["value"] is None
        assert history2["samples"][-1]["quality"] == "attribution_withheld"
        # Legacy persisted rows are preserved, not rewritten with a new unit.
        recorder.db.execute(
            """INSERT INTO recording_blocks(
                device_id,sequence,block_name,address,count,recorded_at,
                outcome,fresh,raw_words_json)
                VALUES('inverter_home',99,'bms_realtime',0x900E,8,?,
                       'success',1,'[700,4000,26,70,70,99,0,0]')""",
            (BASE.isoformat(),))
        block_id = recorder.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        recorder.db.execute(
            """INSERT INTO recording_measurements(
                device_id,sequence,block_id,name,value,unit,recorded_at,
                quality,outcome,fresh)
                VALUES('inverter_home',99,?,'bms_realtime_capacity',700,'%',
                       ?,'fresh_success','success',1)""",
            (block_id, BASE.isoformat()))
        recorder.db.commit()
        legacy = recorder.query_history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=1)).isoformat(),
            channels=["bms_realtime_capacity"], limit=20)
        assert any(sample["unit"] == "raw" and
                   sample["original_unit"] == "%" and
                   sample["unit_status"] == "unresolved" and
                   sample["legacy_unit_row"] is True and
                   sample["value"] == pytest.approx(700.0)
                   for sample in legacy["samples"])
        assert any(sample["sequence"] == 99 and sample["unit"] == "raw"
                   and sample["original_unit"] == "%"
                   for sample in legacy["samples"])
    finally:
        recorder.close()


def test_ram_runtime_withholds_inconsistent_pcu_selector_and_preserves_raw(
        tmp_path):
    clock = FakeClock(base=BASE)
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    try:
        check = {
            "consistent": False, "before_raw": [1], "after_raw": [2],
            "attribution": "withheld", "withheld_reason": "selector_inconsistent",
            "identity_verified": True,
        }
        snapshot = _snapshot(
            1, BASE, pcu_selector=1, pcu_selector_check=check)
        owner.runtime.ingest(snapshot)
        owner.runtime.flush(timeout=2.0)
        history = owner.history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=1)).isoformat(),
            channels=["pcu_selected_lv_power_w"],
            limit=10, include_raw=True)
        row = history["samples"][0]
        assert row["value"] is None
        assert row["quality"] == "attribution_withheld"
        assert row["outcome"] == "attribution_withheld"
        assert row["fresh"] is False
        assert row["raw_words"] == [3990, 533, 1, 10]
        # No selected-module PCU counter was created/integrated from withheld
        # raw evidence.
        assert not owner.runtime.energy.pcu_modules
    finally:
        owner.close()


# --- shared-snapshot /energy sign contract and pagination ---------------------

def test_shared_snapshot_energy_route_sign_contract_metadata_and_pagination(
        tmp_path, monkeypatch):
    import urllib.parse
    from dataclasses import replace
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.catalogue import load_catalogue
    from ari_sofar.devices import CommunicationInterface, Device, Settings
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    from ari_sofar.storage import Store
    from ari_sofar.web.application import create_app

    clock = FakeClock(base=BASE)
    transport = FakeReadTransport(words={
        0x0606: (-10) & 0xFFFF,   # battery1_power = -100 W
        0x0485: (-5) & 0xFFFF,    # inverter active total = -50 W
        0x0488: 8,                # pcc active total = +80 W
        0x0504: (-3) & 0xFFFF,    # load active total = -30 W
    })
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)
    try:
        owner.run_cycle()
        for _ in range(60):
            clock.advance(1.0)
            owner.run_cycle()
        owner.runtime.flush(timeout=3.0)
        start = BASE
        end = BASE + timedelta(seconds=60)

        async def check():
            app = create_app(settings, {"inverter_home": catalogue},
                             str(database), start_workers=False)
            async with TestClient(TestServer(app)) as client:
                async def fetch(channel):
                    query = urllib.parse.urlencode({
                        "start": start.isoformat(), "end": end.isoformat(),
                        "channel": channel})
                    response = await client.get(
                        f"/api/v1/devices/inverter_home/energy?{query}")
                    assert response.status == 200
                    return await response.json()
                battery = await fetch("battery1_power")
                assert battery["status"] == "calculated"
                assert battery["positive_kwh"] == pytest.approx(0.0)
                assert battery["negative_kwh"] < 0
                assert battery["net_kwh"] == pytest.approx(
                    battery["positive_kwh"] + battery["negative_kwh"])
                assert battery["negative_kwh"] == pytest.approx(
                    -100.0 * 60.0 / 3600.0 / 1000.0, rel=1e-6)
                assert battery["source_convention"]["signed"] is True
                assert battery["directional_definition"]["interval"] == \
                    "half_open_[start,end)"
                assert battery["pages"] >= 1
                assert battery["truncated"] is False
                assert battery["coverage_fraction"] <= 1.0
                assert battery["requested_duration_s"] == pytest.approx(60.0)
                assert battery["valid_integrated_duration_s"] == pytest.approx(60.0)
                inverter_ac = await fetch("inverter_active_power_total")
                assert inverter_ac["status"] == "calculated"
                assert inverter_ac["positive_kwh"] == pytest.approx(0.0)
                assert inverter_ac["negative_kwh"] < 0
                assert inverter_ac["net_kwh"] == pytest.approx(
                    inverter_ac["positive_kwh"] + inverter_ac["negative_kwh"])
                pcc = await fetch("pcc_active_power_total")
                assert pcc["status"] == "calculated"
                assert pcc["positive_kwh"] > 0
                assert pcc["negative_kwh"] == pytest.approx(0.0)
                load = await fetch("load_active_power_total")
                assert load["negative_kwh"] < 0
                assert load["net_kwh"] == pytest.approx(
                    load["positive_kwh"] + load["negative_kwh"])
                # Repeated query is idempotent.
                again = await fetch("battery1_power")
                assert again["positive_kwh"] == battery["positive_kwh"]
                assert again["negative_kwh"] == battery["negative_kwh"]
                assert again["net_kwh"] == battery["net_kwh"]
        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_route_pagination_fetch_helper_reports_truncation_and_interruption(
        monkeypatch):
    from ari_sofar.web import routes

    async def fake_fetch(device, *, start=None, end=None, channels=None,
                         limit=1000, after=None, include_raw=False):
        if after is None:
            return {"samples": [{"measurement_id": 1}], "has_more": True,
                    "next_after": 1, "resolution": "minute"}
        return {"samples": [{"measurement_id": 2}], "has_more": False,
                "next_after": None, "resolution": "minute"}

    monkeypatch.setattr(routes, "_fetch_local_history", fake_fetch)
    result = asyncio.run(routes._fetch_local_history_paginated(
        object(), start="a", end="b", channels=["x"]))
    assert result["complete"] is True
    assert result["pages"] == 2
    assert [s["measurement_id"] for s in result["samples"]] == [1, 2]

    async def missing_cursor(device, **kwargs):
        return {"samples": [{"measurement_id": 1}], "has_more": True,
                "next_after": None, "resolution": "minute"}

    monkeypatch.setattr(routes, "_fetch_local_history", missing_cursor)
    truncated = asyncio.run(routes._fetch_local_history_paginated(
        object(), start="a", end="b", channels=["x"]))
    assert truncated["complete"] is False
    assert truncated["truncated"] is True
    assert "cursor" in truncated["error"]

    calls = {"count": 0}

    async def interrupted(device, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return {"samples": [{"measurement_id": 1}], "has_more": True,
                    "next_after": 1, "resolution": "minute"}
        raise RuntimeError("synthetic interrupted retrieval")

    monkeypatch.setattr(routes, "_fetch_local_history", interrupted)
    failed = asyncio.run(routes._fetch_local_history_paginated(
        object(), start="a", end="b", channels=["x"]))
    assert failed["complete"] is False
    assert failed["truncated"] is True
    assert "interrupted retrieval" in failed["error"]


def test_ram_summary_capacity_unit_is_raw_and_legacy_rows_not_rewritten(tmp_path):
    clock = FakeClock(base=BASE)
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    try:
        owner.run_cycle()
        for _ in range(60):
            clock.advance(1.0)
            owner.run_cycle()
        owner.runtime.flush(timeout=3.0)
        rows = owner.runtime.store.db.execute(
            """SELECT unit FROM summary_rows WHERE resolution='minute'
               AND channel='bms_realtime_capacity'""").fetchall()
        assert rows and all(row["unit"] == "raw" for row in rows)
        # Insert a legacy persisted summary row with old unit "%" (no interval
        # bounds); migration/query must preserve that evidence unchanged.
        legacy_start = (BASE + timedelta(minutes=10)).isoformat()
        owner.runtime.store.db.execute(
            """INSERT INTO summary_rows(
                device_id,resolution,bucket_start,channel,unit,value,
                sample_count,covered_seconds,expected_seconds,gap_count,
                quality,delta_wh)
                VALUES('inverter_home','minute',?,'bms_realtime_capacity',
                       '%',70.0,60,60.0,60.0,0,'complete',NULL)""",
            (legacy_start,))
        owner.runtime.store.db.commit()
        query = owner.runtime.store.query(
            start=BASE + timedelta(minutes=10),
            end=BASE + timedelta(minutes=11),
            channels=["bms_realtime_capacity"], limit=10, after=None)
        assert query["samples"][0]["unit"] == "raw"
        assert query["samples"][0]["original_unit"] == "%"
        assert query["samples"][0]["unit_status"] == "unresolved"
        assert query["samples"][0]["legacy_unit_row"] is True
        assert query["samples"][0]["value"] == pytest.approx(70.0)
        assert query["samples"][0]["legacy_summary_row"] is True
    finally:
        owner.close()


def test_direct_energy_checkpoint_restores_partial_bucket_state(tmp_path):
    t0 = BASE
    integrator = EnergyIntegrator(device_id="inverter_home")
    integrator.ingest(_snapshot(1, t0, battery_power=100.0), [], t0)
    integrator.ingest(_snapshot(2, t0 + timedelta(seconds=2),
                                battery_power=100.0), [],
                      t0 + timedelta(seconds=2))
    checkpoint = integrator.checkpoint()
    assert checkpoint["bucket"]["bucket_start"] == \
        t0.replace(second=0, microsecond=0).isoformat()
    assert checkpoint["bucket"]["bucket_stats"]
    restored = EnergyIntegrator(
        device_id="inverter_home", checkpoint=checkpoint)
    assert restored.bucket_start == t0.replace(second=0, microsecond=0)
    restored.ingest(_snapshot(3, t0 + timedelta(seconds=20),
                              battery_power=100.0), [],
                    t0 + timedelta(seconds=20))
    restored.ingest(_snapshot(4, t0 + timedelta(seconds=24),
                              battery_power=100.0), [],
                    t0 + timedelta(seconds=24))
    rows = {row["channel"]: row for row in restored.flush()}
    battery = rows["integrated_battery_charge_wh"]
    # Pre-restart 2 s preserved; downtime 18 s not bridged; post 4 s added.
    assert battery["delta_wh"] == pytest.approx(100.0 * 6.0 / 3600.0)
    assert battery["covered_seconds"] == pytest.approx(6.0)
    assert battery["gap_count"] >= 1


def test_same_interval_conflicting_energy_is_integrity_conflict(tmp_path):
    from ari_sofar.local_acquisition.ram_first import SummaryStore
    from datetime import datetime, timezone
    store = SummaryStore(tmp_path / "conflict.sqlite3",
                         device_id="inverter_home")
    try:
        start = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)
        end = start + timedelta(seconds=60)

        def row(delta, count, covered):
            return {
                "device_id": "inverter_home",
                "bucket_start": start.isoformat(),
                "channel": "integrated_battery_charge_wh",
                "unit": "Wh", "value": delta,
                "min_value": delta, "max_value": delta,
                "first_value": delta, "last_value": delta,
                "sample_count": count, "covered_seconds": covered,
                "expected_seconds": 60.0, "gap_count": 0,
                "quality": "complete", "delta_wh": delta,
                "first_seen_at": start.isoformat(),
                "last_seen_at": end.isoformat(),
                "delta_start_at": start.isoformat(),
                "delta_end_at": end.isoformat(),
                "integration_basis": "exact",
                "quality_details": {"max_gap_s": 1.0},
                "max_gap_s": 1.0,
            }

        store.write_minute([row(10.0, 60, 60.0)])
        store.write_minute([row(12.0, 30, 30.0)])
        stored = store.db.execute(
            "SELECT quality, quality_details FROM summary_rows "
            "WHERE bucket_start=? AND channel='integrated_battery_charge_wh' "
            "AND resolution='minute'",
            (start.isoformat(),)).fetchone()
        assert stored["quality"] == "integrity_conflict"
        assert "same_interval_conflicting_energy" in stored["quality_details"]
    finally:
        store.close()
