import importlib.util
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store

ROOT = Path(__file__).parents[1]


def load_module():
    spec = importlib.util.spec_from_file_location(
        "analyze_electrical_consistency",
        ROOT / "scripts/analyze_electrical_consistency.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Dataset:
    """Minimal persisted evidence builder with exact provenance fields."""

    def __init__(self, path):
        self.store = Store(path)
        self.db = self.store.db
        self.device = "inverter_test"
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
        self.address = {d.id: d.address for d in catalogue.definitions}
        self.base = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        self.counter_index = 0

    def when(self, offset):
        return self.base + timedelta(seconds=offset)

    def add_cycle(self, cycle_id, offset, *, complete=True,
                  catalogue_version="1", decoder_version="decoder-1"):
        when = self.when(offset)
        self.db.execute(
            "INSERT INTO cycles(cycle_id, device_id, started_at, completed_at, "
            "catalogue_id, catalogue_version, decoder_version, overrun) "
            "VALUES (?, ?, ?, ?, 'cat', ?, ?, 0)",
            (cycle_id, self.device, when.isoformat(),
             (when + timedelta(seconds=2)).isoformat() if complete else None,
             catalogue_version, decoder_version))
        return when

    def add_block(self, cycle_id, when, *, name="ac", address=0x0480, count=62,
                  outcome="success", request=None, response=None, raw=None):
        if raw is None and name == "ac":
            raw = [0xFFFF] * 4 + [0] * (count - 4)
        cursor = self.db.execute(
            "INSERT INTO blocks(cycle_id, device_id, name, start_address, "
            "register_count, request_started_at, response_received_at, outcome, "
            "raw_words_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cycle_id, self.device, name, address, count,
             (request or when).isoformat(),
             (response or when + timedelta(seconds=0.2)).isoformat() if outcome == "success"
             else (response or when + timedelta(seconds=5)).isoformat(),
             outcome, json.dumps(raw) if raw is not None else None))
        return self.db.execute("SELECT last_insert_rowid()").fetchone()[0]

    def add_measurement(self, cycle_id, block_id, name, value, when, *,
                        response=None, address=None, raw_words=None,
                        catalogue_version="1", decoder_version="decoder-1",
                        semantic_status="measured"):
        address = self.address[name] if address is None else address
        self.db.execute(
            "INSERT INTO measurements(cycle_id, device_id, name, raw_address, "
            "raw_words_json, value, unit, decoder_version, semantic_status, "
            "catalogue_version, block_id, request_started_at, response_received_at, "
            "catalogue_id) VALUES (?, ?, ?, ?, ?, ?, 'W', ?, ?, ?, ?, ?, ?, 'cat')",
            (cycle_id, self.device, name, address,
             json.dumps(raw_words if raw_words is not None else [0]),
             value, decoder_version, semantic_status, catalogue_version,
             block_id, when.isoformat(),
             (response or when + timedelta(seconds=0.2)).isoformat()))

    def add_state(self, cycle_id, when, code):
        block = self.add_block(cycle_id, when, name="state",
                               address=0x0404, count=1, raw=[code])
        self.add_measurement(cycle_id, block, "inverter_operating_state",
                            float(code), when)
        return block

    def add_ac_cycle(self, cycle_id, offset, *, phases=(40.0, 30.0, 30.0),
                     voltages=(250.0, 250.0, 250.0),
                     currents=(1.0, 1.0, 1.0), total=None,
                     mask=None, block_outcome="success", response=None,
                     extra=(), add_pv_battery=False, reactive_power=0.0,
                     state=None, catalogue_version="1",
                     pcc_power=(0.0, 0.0, 0.0), pcc_current=(0.0, 0.0, 0.0)):
        when = self.add_cycle(cycle_id, offset,
                              catalogue_version=catalogue_version)
        raw = None
        if mask is not None:
            raw = list(mask) + [0] * 58
        block_id = self.add_block(
            cycle_id, when, outcome=block_outcome, response=response, raw=raw)
        if block_outcome != "success":
            return when, block_id
        values = {}
        for index, phase in enumerate(("l1", "l2", "l3")):
            values[f"ac_voltage_{phase}"] = voltages[index]
            values[f"inverter_current_{phase}"] = currents[index]
            values[f"inverter_active_power_{phase}"] = phases[index]
            values[f"pcc_current_{phase}"] = pcc_current[index]
            values[f"pcc_active_power_{phase}"] = pcc_power[index]
        values["inverter_active_power_total"] = (
            sum(phases) if total is None else total)
        values["inverter_reactive_power_total"] = reactive_power
        values["inverter_apparent_power_total_reported"] = 0.0
        values["pcc_active_power_total"] = sum(pcc_power)
        values["pcc_apparent_power_total_reported"] = 0.0
        for name, value in extra:
            values[name] = value
        for name, value in values.items():
            self.add_measurement(cycle_id, block_id, name, value, when,
                                 response=response)
        if state is not None:
            self.add_state(cycle_id, when + timedelta(seconds=0.3), state)
        if add_pv_battery:
            pv_request = when + timedelta(seconds=4)
            pv_response = when + timedelta(seconds=0.6)
            battery_request = when + timedelta(seconds=8)
            battery_response = when + timedelta(seconds=1.0)
            pv = self.add_block(cycle_id, when, name="pv", address=0x0580,
                                count=6, raw=[0] * 6, request=pv_request,
                                response=pv_response)
            battery = self.add_block(cycle_id, when, name="battery",
                                     address=0x0600, count=6, raw=[0] * 6,
                                     request=battery_request,
                                     response=battery_response)
            self.add_measurement(cycle_id, pv, "pv1_power", 100.0, pv_request,
                                 response=pv_response)
            self.add_measurement(cycle_id, pv, "pv2_power", 0.0, pv_request,
                                 response=pv_response)
            self.add_measurement(cycle_id, battery, "battery1_power", 40.0,
                                 battery_request, response=battery_response)
        return when, block_id

    def add_counter(self, parameter, value, when, *, catalogue_version="1",
                    unit="kWh", definition_source="synthetic definition",
                    decoder_version="counter-decoder"):
        self.counter_index += 1
        snapshot = f"snapshot-{self.counter_index}"
        self.store.begin_auxiliary(snapshot, self.device, "counters",
                                   when.isoformat(), "counter-catalogue",
                                   catalogue_version, decoder_version)
        block = self.store.add_auxiliary_block(
            snapshot, parameter,
            BlockResult(parameter, 0x0694, 2, when, when, 1,
                        (0, int(round(value * 100))), "success"))
        self.store.add_auxiliary_value(block, value, unit, None,
                                       "documented_unverified",
                                       definition_source, decoder_version)
        self.store.finish_auxiliary(snapshot, when.isoformat())
        return snapshot

    def close(self):
        self.db.commit()
        self.store.db.close()


def analyze(path, *, start=None, end=None, poll=1.0):
    module = load_module()
    start = start or "2026-12-12T11:59:00+00:00"
    end = end or "2026-12-13T13:00:00+00:00"
    return module.analyze(str(path), "inverter_test", start, end, poll)


def fingerprint(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("cycles", "blocks", "measurements")}
    finally:
        db.close()


def test_analysis_reads_evidence_without_writing(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("cycle-1", 0)
    data.add_ac_cycle("cycle-2", 60)
    data.close()
    before = fingerprint(path)
    result, anomalies = analyze(path)
    assert fingerprint(path) == before
    assert result["coverage"]["cycles"] == 2
    assert result["coverage"]["ac_blocks_analysed"] == 2
    assert result["phase_power"]["reported"]["sum"]["count"] == 2
    # 100 W reported total vs 100 W phase sum in every synthetic cycle.
    assert result["phase_power"]["reported"]["difference_vs_total"]["max"] == 0
    assert "nominal_policy" in result["energy_integration"]
    assert anomalies.export() == {}


def test_report_is_reproducible_for_the_same_interval(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("cycle-1", 0)
    data.close()
    first, _ = analyze(path)
    second, _ = analyze(path)
    assert first == second


def test_power_exceeds_apparent_keeps_sign_and_provenance(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("positive", 0, phases=(300.0, 0.0, 0.0))
    data.add_ac_cycle("negative", 60, phases=(-300.0, 0.0, 0.0))
    data.close()
    result, anomalies = analyze(path)
    comparison = result["apparent_power"]["power_over_apparent"]
    assert comparison["positive"] == 1  # phase L1 of the positive cycle
    assert comparison["negative"] == 1
    assert comparison["comparison"] == "abs(P) > S"
    assert comparison["positive_measurement_qualified"] == 1
    assert comparison["negative_measurement_qualified"] == 1
    ratio = result["apparent_power"]["ratio"]
    # Sign belongs to the signed statistic; the absolute statistic cannot be
    # negative at any percentile.
    assert ratio["signed"]["all_valid"]["min"] < 0
    assert ratio["signed"]["all_valid"]["p05"] < 0
    assert ratio["absolute"]["all_valid"]["min"] >= 0
    assert ratio["absolute"]["all_valid"]["p05"] >= 0
    assert ratio["absolute"]["all_valid"]["max"] > 1
    # Nonactive power is unavailable for the offending phase; nothing is clamped.
    assert result["apparent_power"]["nonactive"]["invalid_radicand_count"] == 2
    records = anomalies.export()["power_magnitude_exceeds_apparent"]["records"]
    assert {record["sign"] for record in records} == {"positive", "negative"}
    assert all(record["power"]["measurement_id"] for record in records)
    assert all(record["power"]["raw_words"] == [0] for record in records)
    assert all(record["phase"] == "l1" for record in records)
    assert all(record["calculation_eligibility"] == "mask_supported_diagnostic"
               for record in records)
    assert all(record["capability"]["mask_state"] == "available"
               for record in records)


def test_boundary_zero_and_zero_apparent_cases(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("boundary", 0, phases=(250.0, -250.0, 250.0))
    data.add_ac_cycle("zero", 60, phases=(0.0, 0.0, 0.0),
                      voltages=(0.0, 0.0, 0.0), currents=(0.0, 0.0, 0.0))
    data.add_ac_cycle("nonzero_power_zero_apparent", 120,
                      phases=(100.0, 100.0, 100.0),
                      voltages=(0.0, 0.0, 0.0), currents=(0.0, 0.0, 0.0))
    data.close()
    result, anomalies = analyze(path)
    comparison = result["apparent_power"]["power_over_apparent"]
    nonactive = result["apparent_power"]["nonactive"]
    assert nonactive["valid_radicand_count"] == 3  # boundary cycle phases
    assert nonactive["value"]["max"] == 0.0
    assert nonactive["unit"] == "VA"
    zero = result["apparent_power"]["zero_apparent"]
    assert zero["zero_current"] == 6
    assert zero["zero_voltage"] == 6
    assert zero["zero_power_with_zero_apparent"] == 3
    assert zero["nonzero_power_with_zero_apparent"] == 3
    # abs(P) == S is mathematically consistent, not an inconsistency; nonzero P
    # with zero apparent power is an inconsistency, never a division.
    assert comparison["positive"] == 3 and comparison["negative"] == 0
    assert result["apparent_power"]["ratio"]["signed"]["all_valid"]["count"] == 3
    assert anomalies.export()["nonzero_power_zero_apparent"]["count"] == 3


def test_invalid_mask_self_bits_are_not_interpreted(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    # Self-bits (base+0..3) clear while other bits are set.
    data.add_ac_cycle("cycle", 0, mask=[0xFFFF, 0xFFFF, 0xFFFF, 0xFFF0])
    data.close()
    result, anomalies = analyze(path)
    assert result["capability"]["mask_states"]["self_bits_clear"] == 1
    assert result["capability"]["phase_register_status"] == {"unknown": 3}
    assert result["phase_power"]["mask_supported"]["sum"]["count"] == 0
    export = anomalies.export()["invalid_capability_mask"]
    assert export["count"] == 1
    assert export["records"][0]["reason"].startswith("self-bits")


def test_failed_ac_block_is_excluded_and_breaks_integration(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("before", 0)
    data.add_ac_cycle("failed", 1, block_outcome="failed")
    data.add_ac_cycle("after", 2)
    data.close()
    result, _ = analyze(path)
    energy = result["energy_integration"]
    assert energy["samples"]["count"] == 2
    assert energy["failures"]["reasons"] == {"ac_request_failed": 1}
    assert result["coverage"]["ac_block_outcomes"]["failed"] == 1
    nominal = energy["nominal_policy"]
    assert nominal["coverage_seconds"] == 0
    assert any("acquisition_failure" in interval["reason"]
               for interval in nominal["excluded_intervals"])


def test_request_and_response_offsets_are_reported_separately(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("cycle", 0, add_pv_battery=True)
    data.close()
    result, _ = analyze(path)
    offsets = result["acquisition_offsets_seconds"]
    # Request starts span 8 s; responses span 2 s because latency varies.
    assert offsets["request_start"]["median"] == 8.0
    assert offsets["response_received"]["median"] == 0.8
    first = result["energy_integration"]["samples"]["first_response_at"]
    assert first.startswith("2026-12-12T12:00:00.200000")


def test_counter_reset_and_daily_boundary_never_count_as_increments(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    base = data.base
    data.add_counter("battery_charge_daily", 0.74, base)
    data.add_counter("battery_charge_daily", 0.75, base + timedelta(minutes=1))
    data.add_counter("battery_charge_daily", 0.04, base + timedelta(minutes=2))
    data.add_counter("battery_charge_daily", 0.05, base + timedelta(days=1))
    data.close()
    result, _ = analyze(path)
    counter = result["counter_increments"]["battery_charge_daily"]
    assert counter["not_comparable_identities"] is False
    series = counter["series"][0]
    kinds = [event["kind"] for event in series["events"]]
    assert "reset_or_rollover_unresolved" in kinds
    assert "daily_reset_boundary" in kinds
    increment_segments = [segment for segment in series["segments"]
                          if segment["difference"] not in (None, "0")]
    # Only 74 -> 75 is countable; the reset and the day boundary are not.
    assert [segment["difference"] for segment in increment_segments] == ["0.01"]
    assert all(segment["start"]["block_id"] and segment["end"]["block_id"]
               for segment in increment_segments)
    counted = increment_segments[0]
    assert counted["continuity"]["continuous_increment_verified"] is False
    assert counted["reset_timezone_status"] == "unresolved"
    assert counted["confirmed_inverter_local_reset_boundary"] is False
    daily = [event for event in series["events"]
             if event["kind"] == "daily_reset_boundary"][0]
    assert daily["daily_boundary_basis"] == "utc_acquisition_date"
    assert daily["daily_boundary_status"].startswith("diagnostic_utc_date")
    assert daily["confirmed_inverter_local_reset_boundary"] is False
    assert daily["reset_timezone_status"] == "unresolved"


def test_mixed_counter_catalogue_versions_are_not_comparable(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_counter("battery_charge_daily", 10.0, data.base,
                     catalogue_version="1")
    data.add_counter("battery_charge_daily", 11.0,
                     data.base + timedelta(minutes=1), catalogue_version="2")
    data.close()
    result, anomalies = analyze(path)
    counter = result["counter_increments"]["battery_charge_daily"]
    assert counter["not_comparable_identities"] is True
    assert len(counter["identities"]) == 2
    assert all(not series["segments"] for series in counter["series"])
    assert anomalies.export()["incompatible_counter_definitions"]["count"] == 1


def test_cycle_without_blocks_is_counted_and_blocks_integration(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_cycle("empty", 30)
    data.close()
    result, _ = analyze(path)
    assert result["coverage"]["cycles_without_blocks"] == 1
    assert result["energy_integration"]["failures"]["reasons"] == {
        "cycle_without_blocks": 1}


def test_duplicate_measurement_identity_is_not_silently_overwritten(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    when, block = data.add_ac_cycle("cycle", 0)
    data.add_measurement("cycle", block, "inverter_active_power_l1", 999.0, when)
    data.close()
    result, anomalies = analyze(path)
    assert result["coverage"]["duplicate_measurement_names"] == 1
    record = anomalies.export()["duplicate_measurement_identity"]["records"][0]
    assert len(record["measurement_ids"]) == 2
    assert result["phase_power"]["reported"]["sum"]["count"] == 0


def test_measurement_context_mismatch_is_excluded(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    _, first_block = data.add_ac_cycle("first", 0)
    when, _ = data.add_ac_cycle("second", 60)
    data.add_measurement("second", first_block, "inverter_active_power_l1",
                         999.0, when)
    data.close()
    result, anomalies = analyze(path)
    assert anomalies.export()["measurement_context_mismatch"]["count"] >= 1
    assert result["phase_power"]["reported"]["sum"]["count"] == 2


def test_operating_state_mapping_is_documented_and_unknown_codes_stay_unknown(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("first", 0, state=2)
    data.add_ac_cycle("second", 1, state=2)
    data.add_ac_cycle("third", 2, state=7)
    data.add_ac_cycle("fourth", 3)
    data.close()
    result, anomalies = analyze(path)
    state = result["operating_state"]
    assert state["mapping"] == {"2": "grid_connected"}
    assert state["coverage"]["by_category"] == {
        "grid_connected": 2, "unknown_code_7": 1, "state_not_observed": 1}
    assert state["coverage"]["state_observations"] == 3
    assert state["coverage"]["same_cycle_observation_coverage"] == 0.75
    assert state["observation_intervals_seconds"]["count"] == 2
    assert state["max_observation_gap_seconds"] >= 1.0
    # One observed code change; the missing state is not carried forward.
    assert len(state["transitions"]) == 1
    assert state["transitions"][0]["from"]["code"] == 2
    assert state["transitions"][0]["to"]["code"] == 7
    categories = [segment["state_category"] for segment in state["segments"]]
    assert categories == ["grid_connected", "unknown_code_7",
                          "state_not_observed"]
    assert state["segments"][0]["state_codes"] == [2]
    assert state["segments"][1]["state_codes"] == [7]
    assert state["segments"][2]["state_codes"] == []
    assert anomalies.export()["operating_state_transition"]["count"] == 1


def test_state_statuses_and_last_known_state_are_not_same_cycle(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    when, _ = data.add_ac_cycle("acquired", 0, state=2)
    data.add_ac_cycle("fresh", 30)
    data.add_ac_cycle("stale", 120)
    failed_at = data.when(180)
    data.add_cycle("failed", 180)
    data.add_block("failed", failed_at, name="state", address=0x0404,
                   count=1, outcome="communication_error", raw=None)
    data.close()
    result, _ = analyze(path)
    state = result["operating_state"]
    assert state["coverage"]["by_status"] == {
        "acquired": 1, "not_requested": 2, "failed": 1}
    assert state["coverage"]["by_category"]["state_not_observed"] == 3
    last = state["last_known_state"]
    assert last["cycles_with_last_known"] == 3
    assert last["fresh_last_known_cycles"] == 1
    assert last["stale_last_known_cycles"] == 2
    assert last["last_known_state"]["code"] == 2
    # Last-known state is never used as a state-conditioned same-cycle bin.
    categories = {item["state_category"] for item in
                  result["current_floor"]["bins"]}
    assert categories == {"grid_connected", "state_not_observed"}


def test_internal_dc_bus_is_included_with_state_conditioning(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    when, block = data.add_ac_cycle("cycle", 0, state=2, reactive_power=0.0)
    bus_block = data.add_block("cycle", when, name="dc_bus_voltage",
                               address=0x06CC, count=1, raw=[6843])
    data.add_measurement("cycle", bus_block, "dc_bus_voltage", 684.3, when,
                         address=0x06CC, raw_words=[6843])
    data.close()
    result, _ = analyze(path)
    internal = result["internal_measurements"]["dc_bus_voltage"]
    assert internal["samples"] == 1
    assert abs(internal["summary"]["median"] - 684.3) < 1e-9
    assert internal["by_state"]["grid_connected"]["count"] == 1
    assert internal["correlations"]["total_active_power_w"]["count"] == 1
    assert internal["correlations"]["total_active_power_w"]["pearson"] is None
    assert "not causal" in internal["note"]


def test_operating_segments_break_on_catalogue_version(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("first", 0, state=2, catalogue_version="1")
    data.add_ac_cycle("second", 1, state=2, catalogue_version="2")
    data.close()
    result, _ = analyze(path)
    segments = result["operating_state"]["segments"]
    assert [segment["identity"]["catalogue_version"] for segment in segments] == [
        "1", "2"]


def test_current_floor_bins_keep_direction_and_absolute_statistics(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    for index in range(10):
        data.add_ac_cycle(f"zero-{index}", index, phases=(0.0, 0.0, 0.0),
                          voltages=(230.0, 230.0, 230.0),
                          currents=(1.2, 1.2, 1.2))
    for index in range(10):
        data.add_ac_cycle(f"low-{index}", 10 + index, phases=(5.0, 5.0, 5.0),
                          voltages=(230.0, 230.0, 230.0),
                          currents=(1.2, 1.2, 1.2))
    for index in range(10):
        data.add_ac_cycle(f"high-{index}", 20 + index,
                          phases=(600.0, 600.0, 600.0),
                          voltages=(230.0, 230.0, 230.0),
                          currents=(3.0, 3.0, 3.0))
    data.close()
    result, _ = analyze(path)
    floor = result["current_floor"]
    zero = [item for item in floor["bins"]
            if item["phase"] == "l1" and item["absolute_power_bin_w"] == "zero"]
    assert len(zero) == 1 and zero[0]["direction"] == "zero"
    assert zero[0]["observations"] == 10
    assert zero[0]["nonactive_power_va"]["unit"] == "VA"
    assert zero[0]["pf_signed"]["unit"] == "1"
    assert zero[0]["capability_status"] == "mask_words_in_block"
    assert zero[0]["eligibility"] == "mask_and_measurement_qualified"
    assert zero[0]["pf_absolute"]["min"] >= 0
    assessment = [item for item in floor["assessment"]
                  if item["phase"] == "l1"][0]
    assert assessment["current_floor_supported"] is True
    assert assessment["zero_current_median"] == 1.2
    assert assessment["high_current_median"] == 3.0
    summary = floor["summary"]
    # L1 has one physical phase even if it was assessed in two layouts; here
    # only the current layout exists.
    assert summary["supported_phases"] == ["l1", "l2", "l3"]
    assert summary["supported_phase_count"] == 3
    assert summary["temporal_persistence_verified"] is False
    assert summary["scope"] == "observed_interval_only"
    assert summary["heuristic_parameters"]["status"].startswith(
        "research heuristic")
    assert summary["conclusion"] == "evidence_supports_an_observed_low_power_current_floor"


def test_current_floor_summary_counts_physical_phases_not_layouts():
    from collections import Counter, defaultdict

    module = load_module()
    bin_data = defaultdict(lambda: {
        "count": 0, "voltage": [], "current": [], "apparent": [],
        "nonactive": [], "nonactive_unavailable": 0,
        "pf_signed": [], "pf_absolute": []})
    totals = Counter()
    for layout in ("layout-a", "layout-b"):
        for direction, label, current in (
                ("zero", "zero", 1.2), ("positive", "0-10", 1.2),
                ("positive", ">500", 3.0)):
            key = (layout, "state_not_observed", "l1", direction, label)
            bin_data[key]["count"] = 10
            bin_data[key]["voltage"] = [230.0] * 10
            bin_data[key]["current"] = [current] * 10
            bin_data[key]["apparent"] = [current * 230.0] * 10
            bin_data[key]["nonactive"] = [0.0] * 10
            bin_data[key]["pf_signed"] = [1.0] * 10
            bin_data[key]["pf_absolute"] = [1.0] * 10
        totals[(layout, "state_not_observed", "l1")] = 30
    report = module.current_floor_report(bin_data, totals)
    assert report["summary"]["supported_phase_assessments"] == 2
    assert report["summary"]["supported_phases"] == ["l1"]
    assert report["summary"]["supported_phase_count"] == 1
    assert report["summary"]["conclusion"] == (
        "evidence_supports_an_observed_low_power_current_floor")


def test_reactive_transitions_preserve_exact_provenance(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("zero", 0, reactive_power=0.0)
    data.add_ac_cycle("nonzero", 1, reactive_power=10.0)
    data.add_ac_cycle("back", 2, reactive_power=0.0)
    data.close()
    result, anomalies = analyze(path)
    report = result["reactive_power"]
    assert report["total_q_values"]["samples"] == 3
    assert report["total_q_values"]["mask_status"] == {"supported": 3}
    assert report["transitions"]["count"] == 2
    summary = report["transitions"]["summary"]
    assert summary["zero_to_nonzero"] == 1
    assert summary["nonzero_to_zero"] == 1
    assert summary["increase"] == 1 and summary["decrease"] == 1
    first = report["transitions"]["records"][0]
    assert first["from"]["measurement_id"] and first["to"]["measurement_id"]
    assert first["from"]["observed_at"] and first["to"]["observed_at"]
    assert first["delta_var"] == 10.0
    assert anomalies.export()["total_q_transition"]["count"] == 2


def test_export_includes_analysis_version_methodology_and_units(tmp_path):
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("cycle", 0, state=2)
    data.close()
    result, _ = analyze(path)
    assert result["analysis_version"] == "0.4.3b0"
    assert result["identity"]["state_register"] == "0x0404"
    assert result["identity"]["catalogue_identities"] == [
        {"catalogue_id": "cat", "catalogue_version": "1"}]
    assert result["current_floor"]["bins"][0]["nonactive_power_va"]["unit"] == "VA"
    assert result["operating_state"]["mapping"]["2"] == "grid_connected"
    assert result["operating_state"]["conditions"]["grid_connected"]["cycles"] == 1


def test_anomaly_examples_are_bounded_but_full_export_is_complete():
    module = load_module()
    anomalies = module.Anomalies(limit=1)
    anomalies.add("example", {"measurement_id": 1})
    anomalies.add("example", {"measurement_id": 2})
    inline = anomalies.export()["example"]
    assert inline["count"] == 2 and inline["truncated"] is True
    assert len(inline["records"]) == 1
    full = anomalies.full_export()["example"]
    assert [record["measurement_id"] for record in full] == [1, 2]


def test_quantization_report_preserves_observed_grid():
    module = load_module()
    report = module.quantization_report({0.0: 5, 10.0: 3, 20.0: 1})
    assert report["distinct_values"] == 3
    assert report["sample_count"] == 9
    assert report["observed_steps"] == [10.0]
    assert report["smallest_nonzero_step"] == 10.0


def test_open_read_only_rejects_writes(tmp_path):
    module = load_module()
    path = tmp_path / "history.sqlite"
    data = Dataset(path)
    data.add_ac_cycle("cycle", 0)
    data.close()
    db = module.open_read_only(str(path))
    try:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM measurements")
    finally:
        db.close()
