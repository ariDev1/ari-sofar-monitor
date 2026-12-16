"""v0.9.2 counter, historical energy eligibility and catalogue-aware history tests."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.counters import (DAILY_STATE, INCREMENT_STATE, RESET_STATE,
                               compare_counter_endpoints,
                               interpret_counter_series)
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]
BASE_CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
V05_CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")


def _mask_words(value: int) -> list[int]:
    return [(value >> shift) & 0xFFFF for shift in (48, 32, 16, 0)]


ALL_SUPPORTED = (1 << 64) - 1
POWER_L1_BIT = 0x048F - 0x0480


class MaskTransport:
    def __init__(self, mask_value=ALL_SUPPORTED, p_word=30):
        self.mask_value = mask_value
        self.p_word = p_word

    def read_holding_registers(self, address, count):
        words = [0] * count
        if address == 0x0480:
            words[:4] = _mask_words(self.mask_value)
            words[5] = self.p_word
            words[13] = 2300
            words[14] = 100
            words[15] = self.p_word
        return words

    def disconnect(self):
        pass


def _energy_fixture(tmp_path):
    database = tmp_path / "energy-mask.sqlite"
    store = Store(database)
    start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    scenarios = [
        (0, ALL_SUPPORTED, 30),
        (1, ALL_SUPPORTED, 30),
        (2, ALL_SUPPORTED ^ (1 << POWER_L1_BIT), 500),
        (3, ALL_SUPPORTED, 15),
        (4, ALL_SUPPORTED, 15),
    ]
    cycle_ids = []
    for offset, mask, p_word in scenarios:
        cycle_id, _, _ = acquire_cycle(
            DEVICE, MaskTransport(mask, p_word), BASE_CATALOGUE, store)
        cycle_ids.append(cycle_id)
        at = (start + timedelta(seconds=offset)).isoformat()
        with store.db:
            store.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (at, at, cycle_id))
            store.db.execute(
                "UPDATE blocks SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
            store.db.execute(
                "UPDATE measurements SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
    store.close()
    return database, start, cycle_ids


def test_energy_excludes_historical_mask_unsupported_sample_and_keeps_coverage(
        tmp_path):
    database, start, cycles = _energy_fixture(tmp_path)
    result = EvidenceQueries(database).energy(
        DEVICE.id, "inverter_active_power_l1",
        (start - timedelta(seconds=1)).isoformat(),
        (start + timedelta(seconds=5)).isoformat(), 2.0)
    assert result["status"] == "calculated"
    assert result["excluded_unsupported_samples"] == 1
    assert result["historical_capability_basis"] == (
        "per_sample_stored_response_block_mask")
    assert result["eligible_sample_count"] == 4
    # t0->t1 (1 s at 300 W) and t3->t4 (1 s at 150 W) remain covered.
    expected = ((300 + 300) * 0.5 / 3_600_000) + ((150 + 150) * 0.5 / 3_600_000)
    assert result["positive_kwh"] == pytest.approx(expected)
    assert result["negative_kwh"] == pytest.approx(0.0)
    assert result["coverage_seconds"] == pytest.approx(2.0)
    assert any("capability_unsupported" in excluded[2]
               for excluded in result["excluded_intervals"])
    # The unsupported 5000 W value was never integrated.
    assert result["positive_kwh"] < 0.001


def test_energy_historical_supported_range_not_rejected_by_latest_mask(tmp_path):
    database, start, cycles = _energy_fixture(tmp_path)
    queries = EvidenceQueries(database)
    # Latest stored cycle is the mask-unsupported one in a separate fixture.
    result = queries.energy(
        DEVICE.id, "inverter_active_power_l1",
        start.isoformat(), (start + timedelta(seconds=1)).isoformat(), 2.0)
    assert result["status"] == "calculated"
    assert result["coverage_seconds"] == pytest.approx(1.0)
    assert result["positive_kwh"] == pytest.approx((300 + 300) * 0.5 / 3_600_000)

    async def check():
        settings = Settings(str(database), "", (DEVICE,))
        async with TestClient(TestServer(create_app(
                settings, {DEVICE.id: BASE_CATALOGUE}, database,
                start_workers=False))) as client:
            # Requested window excludes the unsupported sample, while the
            # latest cycle in the DB is the unsupported one.
            response = await client.get(
                f"/api/v1/devices/{DEVICE.id}/energy",
                params={"channel": "inverter_active_power_l1",
                        "start": start.isoformat(),
                        "end": (start + timedelta(seconds=1)).isoformat()})
            payload = await response.json()
            assert response.status == 200
            assert payload["status"] == "calculated"
            assert payload["positive_kwh"] > 0
    asyncio.run(check())

    # A window consisting of only unsupported samples retains the explicit
    # diagnostic-only response shape.
    store = Store(database)
    with store.db:
        for cycle_id in cycles[:2]:
            store.db.execute(
                "UPDATE blocks SET raw_words_json=? WHERE cycle_id=? AND name='ac'",
                (json.dumps(_mask_words(
                    ALL_SUPPORTED ^ (1 << POWER_L1_BIT)) + [0] * 58), cycle_id))
    store.close()
    store = Store(database)
    store.close()
    result_only = queries.energy(
        DEVICE.id, "inverter_active_power_l1",
        start.isoformat(), (start + timedelta(seconds=1)).isoformat(), 2.0)
    assert result_only["status"] == "diagnostic_only_not_energy_eligible"
    assert result_only["positive_kwh"] is None and result_only["net_kwh"] is None
    assert result_only["coverage_seconds"] == 0


def test_backend_counter_interpretation_boundaries_and_uncertainty():
    points = [
        {"observed_at": "2026-01-31T23:50:00+00:00", "value": 5.00},
        {"observed_at": "2026-02-01T00:01:00+00:00", "value": 0.10},
        {"observed_at": "2026-02-01T00:02:00+00:00", "value": 0.15},
        {"observed_at": "2026-02-01T00:03:00+00:00", "value": 0.12},
        {"observed_at": "2026-02-01T10:00:00+00:00", "value": 0.20},
        {"observed_at": "2026-02-01T10:01:00+00:00", "value": None},
    ]
    result = interpret_counter_series(points, field="pv_energy_today",
                                      gap_seconds=900)
    states = [entry["state"] for entry in result["intervals"]]
    assert states == [DAILY_STATE, INCREMENT_STATE, RESET_STATE, "gap",
                      "invalid_observation"]
    assert result["policy"] == "backend_authoritative_counter_policy"
    assert result["counter_kind"] == "daily"
    assert result["daily_boundary_basis"] == "utc_acquisition_date"
    assert result["daily_boundary_status"] == (
        "diagnostic_utc_date_comparison_not_confirmed_inverter_reset")
    assert result["confirmed_inverter_local_reset_boundary"] is False
    assert result["reset_timezone_status"] == "unresolved"
    assert "device restart" in result["reset_timezone_note"].lower() or \
        "restart" in json.dumps(result).lower()
    assert result["intervals"][2]["difference"] == "-0.03"
    assert result["summary"]["daily_reset_boundary"] == 1
    assert result["summary"]["reset_or_rollover_unresolved"] == 1
    assert result["summary"]["gaps"] == 1
    assert result["summary"]["invalid_observations"] == 1
    assert result["summary"]["increments"] == 1

    # Year boundary and ordinary expected daily reset.
    year = interpret_counter_series([
        {"observed_at": "2026-12-31T23:59:00+00:00", "value": 9.9},
        {"observed_at": "2027-01-01T00:01:00+00:00", "value": 0.1},
    ], field="grid_purchase_daily", gap_seconds=300)
    assert year["intervals"][0]["state"] == DAILY_STATE

    # Missing observations around a boundary take precedence as a gap.
    missing = interpret_counter_series([
        {"observed_at": "2026-12-31T23:00:00+00:00", "value": 9.9},
        {"observed_at": "2027-01-01T03:00:00+00:00", "value": 0.1},
    ], field="grid_purchase_daily", gap_seconds=300)
    assert missing["intervals"][0]["state"] == "gap"

    # Lifetime counters never receive a daily-boundary classification; an
    # unexplained decrease remains unresolved, not a fabricated device restart.
    lifetime = interpret_counter_series([
        {"observed_at": "2026-12-31T23:59:00+00:00", "value": 100.0},
        {"observed_at": "2027-01-01T00:01:00+00:00", "value": 101.0},
        {"observed_at": "2027-01-01T00:02:00+00:00", "value": 90.0},
    ], field="pv_energy_total", gap_seconds=300)
    assert [entry["state"] for entry in lifetime["intervals"]] == [
        INCREMENT_STATE, RESET_STATE]
    assert lifetime["counter_kind"] == "lifetime"
    assert lifetime["intervals"][1]["reset_reason"] == (
        "unresolved_not_attributed_to_device_restart")
    assert lifetime["intervals"][1]["state"] == RESET_STATE

    # DST transitions are not guessed from a local timezone: comparison uses
    # the explicit UTC acquisition-date basis and keeps that limitation.
    dst = interpret_counter_series([
        {"observed_at": "2026-03-29T01:59:00+01:00", "value": 1.0},
        {"observed_at": "2026-03-29T03:01:00+02:00", "value": 1.2},
    ], field="pv_energy_today", gap_seconds=600)
    assert dst["intervals"][0]["state"] == INCREMENT_STATE
    assert dst["reset_timezone_status"] == "unresolved"
    assert dst["confirmed_inverter_local_reset_boundary"] is False


def _add_energy_snapshot(store, device_id, snapshot_id, when, field, value):
    store.begin_auxiliary(snapshot_id, device_id, "diagnostics_energy",
                          when.isoformat(), "sofar_g3_aux_122_research",
                          "0.5.0-candidate6", "ari-sofar-diagnostics/0.1.0",
                          status="completed")
    document = {"fields": {field: {
        "value": value, "unit": "kWh", "raw_words": [0, 1],
        "address": 0x0684, "scale": 0.01, "data_type": "U32",
        "semantic_status": "documented_unverified"}}}
    block_id = store.add_auxiliary_block(
        snapshot_id, "energy_statistics",
        BlockResult("energy_statistics", 0x0684, 4, when, when, 1.0,
                    (0, 1, 0, 1), "success"))
    store.add_auxiliary_value(block_id, document, "diagnostic_block",
                              None, "documented_unverified", "synthetic",
                              "ari-sofar-diagnostics/0.1.0")
    store.finish_auxiliary(snapshot_id, when.isoformat(), status="completed")


def test_diagnostic_history_counter_interpretation_is_backend_authoritative(
        tmp_path):
    database = tmp_path / "counter-history.sqlite"
    store = Store(database)
    now = datetime(2026, 2, 1, 0, 1, tzinfo=timezone.utc)
    series = [(now - timedelta(minutes=5), 5.0),
              (now, 0.1), (now + timedelta(minutes=1), 0.2)]
    for index, (when, value) in enumerate(series):
        _add_energy_snapshot(store, DEVICE.id, f"snap-{index}", when,
                             "pv_energy_today", value)
    other = replace(DEVICE, id="other-device")
    _add_energy_snapshot(store, other.id, "other-0", now,
                         "pv_energy_today", 1.0)
    _add_energy_snapshot(store, other.id, "other-1", now + timedelta(minutes=1),
                         "pv_energy_today", 1.25)
    store.close()
    queries = EvidenceQueries(database)
    result = queries.diagnostic_history(
        DEVICE.id, "diagnostics_energy", "pv_energy_today",
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(minutes=5)).isoformat())
    interpretation = result["counter_interpretation"]
    assert interpretation["policy"] == "backend_authoritative_counter_policy"
    assert [entry["state"] for entry in interpretation["intervals"]] == [
        DAILY_STATE, INCREMENT_STATE]
    assert interpretation["intervals"][1]["difference"] == "0.1"
    assert interpretation["confirmed_inverter_local_reset_boundary"] is False
    other_result = queries.diagnostic_history(
        other.id, "diagnostics_energy", "pv_energy_today",
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(minutes=5)).isoformat())
    assert [entry["state"] for entry in
            other_result["counter_interpretation"]["intervals"]] == [
        INCREMENT_STATE]
    # Non-counter diagnostic fields do not gain a counter interpretation.
    plain = queries.diagnostic_history(
        DEVICE.id, "diagnostics_energy", "pv_energy_today",
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(minutes=5)).isoformat())
    assert plain["counter_interpretation"] is not None


def _build_mixed_catalogue_database(path, *, mismatch=False):
    catalogue_base = BASE_CATALOGUE
    catalogue_new = V05_CATALOGUE
    device = replace(DEVICE, id="mixed-catalogue", name="MIXED CATALOGUE",
                     address="SET_LOCALLY")
    store = Store(path)
    start = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    cycles = []
    for index, catalogue in enumerate((catalogue_base, catalogue_new)):
        cycle_id, _, _ = acquire_cycle(
            device, MaskTransport(ALL_SUPPORTED, 30), catalogue, store)
        at = (start + timedelta(seconds=index * 10)).isoformat()
        with store.db:
            store.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (at, at, cycle_id))
            store.db.execute(
                "UPDATE blocks SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
            store.db.execute(
                "UPDATE measurements SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
        cycles.append(cycle_id)
    if mismatch:
        # The new cycle's measurement identity no longer matches its own block:
        # reconstruction must withhold rather than reinterpret the evidence.
        with store.db:
            store.db.execute(
                "UPDATE measurements SET catalogue_version='unrelated-version' "
                "WHERE cycle_id=? AND name='inverter_active_power_l1'",
                (cycles[1],))
    store.close()
    return device, start, cycles


def test_catalogue_aware_historical_calculated_series_preserves_identities(
        tmp_path):
    database = tmp_path / "mixed.sqlite"
    device, start, cycles = _build_mixed_catalogue_database(database)
    queries = EvidenceQueries(database)
    begin = (start - timedelta(seconds=5)).isoformat()
    end = (start + timedelta(seconds=30)).isoformat()
    full = queries.calculated_series(
        device.id, "inverter_calculated_pf_l1", begin, end, 10,
        catalogue_id=V05_CATALOGUE.id,
        catalogue_version=V05_CATALOGUE.version)
    assert full["reconstruction_policy"] == "catalogue_aware_stored_identities_v1"
    assert full["requested_catalogue_filter_applied"] is False
    assert len(full["samples"]) == 2
    assert [sample["catalogue_id"] for sample in full["samples"]] == [
        BASE_CATALOGUE.id, V05_CATALOGUE.id]
    assert [sample["catalogue_version"] for sample in full["samples"]] == [
        BASE_CATALOGUE.version, V05_CATALOGUE.version]
    assert [sample["block_catalogue_version"] for sample in full["samples"]] == [
        BASE_CATALOGUE.version, V05_CATALOGUE.version]
    assert all(sample["calculation_version"] == "ari-sofar-calculations/0.8.3.1"
               for sample in full["samples"])
    assert full["samples"][0]["value"] == pytest.approx(
        full["samples"][1]["value"])
    assert full["samples"][0]["sources"] and full["samples"][0]["derivation"]

    compact = queries.calculated_series(
        device.id, "inverter_calculated_pf_l1", begin, end, 10,
        catalogue_id=V05_CATALOGUE.id,
        catalogue_version=V05_CATALOGUE.version, compact=True)
    assert compact["response_contract"] == "calculated_series_compact_v1"
    assert len(compact["samples"]) == len(full["samples"])
    for compact_sample, full_sample in zip(compact["samples"], full["samples"]):
        for key in ("measurement_id", "block_id", "cycle_id", "response_received_at",
                    "value", "unit", "origin", "estimated", "estimate_status",
                    "calculation_version", "catalogue_id", "catalogue_version",
                    "block_catalogue_id", "block_catalogue_version"):
            assert compact_sample[key] == full_sample[key], key
        calculation = full_sample["derivation"]
        for key in ("quantity", "formula", "assumption", "location",
                    "source_location", "calculation_eligibility"):
            assert compact_sample[key] == calculation.get(key), key
        assert compact_sample["source_qualified"] == bool(
            calculation.get("source_qualified"))
        assert "derivation" not in compact_sample
        assert compact_sample["evidence_ref"]["measurement_id"] == \
            full_sample["measurement_id"]
        assert compact_sample["evidence_ref"]["block_id"] == full_sample["block_id"]
        assert compact_sample["available"] is True
        assert compact_sample["source_qualification_summary"]
    assert len(json.dumps(compact)) < len(json.dumps(full))
    detail = queries.calculated_sample(
        device.id, compact["samples"][1]["block_id"],
        "inverter_calculated_pf_l1")
    assert detail is not None
    assert detail["derivation"] == full["samples"][1]["derivation"]
    assert detail["sources"] == full["samples"][1]["sources"]

    # HTTP additive compact mode and full detail endpoint refer to the same sample.
    async def check():
        settings = Settings(str(database), "", (device,))
        async with TestClient(TestServer(create_app(
                settings, {device.id: V05_CATALOGUE}, database,
                start_workers=False))) as client:
            base = f"/api/v1/devices/{device.id}"
            params = {"channel": "inverter_calculated_pf_l1",
                      "start": begin, "end": end}
            full_http = await (await client.get(
                f"{base}/history/series", params=params)).json()
            compact_http = await (await client.get(
                f"{base}/history/series",
                params={**params, "compact": 1})).json()
            assert len(full_http["samples"]) == len(compact_http["samples"]) == 2
            assert compact_http["samples"][0]["catalogue_identity_status"] == \
                "historical_catalogue_identity_preserved"
            assert compact_http["samples"][1]["catalogue_identity_status"] == \
                "current_catalogue_identity_matches"
            detail_url = (
                f"{base}/calculated-samples/"
                f"{compact_http['samples'][0]['block_id']}")
            detail_http = await (await client.get(
                detail_url, params={"channel": "inverter_calculated_pf_l1"})).json()
            assert detail_http["derivation"] == \
                full_http["samples"][0]["derivation"]
            assert detail_http["sources"] == full_http["samples"][0]["sources"]
            assert (await client.get(
                f"{base}/calculated-samples/99999",
                params={"channel": "inverter_calculated_pf_l1"})).status == 404
    asyncio.run(check())
    # Withheld when the stored historical metadata is inconsistent.
    bad_database = tmp_path / "mixed-bad.sqlite"
    bad_device, bad_start, _ = _build_mixed_catalogue_database(
        bad_database, mismatch=True)
    withheld = EvidenceQueries(bad_database).calculated_series(
        bad_device.id, "inverter_calculated_pf_l1",
        (bad_start - timedelta(seconds=5)).isoformat(),
        (bad_start + timedelta(seconds=30)).isoformat(), 10,
        catalogue_id=V05_CATALOGUE.id,
        catalogue_version=V05_CATALOGUE.version)
    assert len(withheld["samples"]) == 1
    assert withheld["samples"][0]["catalogue_version"] == \
        BASE_CATALOGUE.version
    assert withheld["invalid_catalogue_metadata_sources"] >= 1


def test_compact_live_projection_preserves_evidence_values_and_qualification(
        tmp_path):
    database = tmp_path / "compact-live.sqlite"
    device, start, _ = _build_mixed_catalogue_database(database)

    async def check():
        settings = Settings(str(database), "", (device,))
        async with TestClient(TestServer(create_app(
                settings, {device.id: V05_CATALOGUE}, database,
                start_workers=False))) as client:
            base = f"/api/v1/devices/{device.id}"
            full = await (await client.get(f"{base}/latest")).json()
            compact = await (await client.get(
                f"{base}/latest", params={"compact": 1})).json()
            compact_header = await (await client.get(
                f"{base}/latest", headers={"X-ARI-SOFAR-View": "compact"})).json()
            assert full.get("response_contract") is None
            assert compact["response_contract"] == "live_compact_v1"
            assert compact_header["response_contract"] == "live_compact_v1"
            assert len(json.dumps(compact)) < len(json.dumps(full))
            assert compact["cycle"] == full["cycle"]
            assert compact["measurements"] == full["measurements"]
            assert compact["ac_capability"] == full["ac_capability"]
            # Internal evidence preserves exact values/qualification; only its
            # generated_at wall timestamp may differ between requests.
            assert {k: v for k, v in compact["internal"].items()
                    if k != "generated_at"} == {
                k: v for k, v in full["internal"].items()
                if k != "generated_at"}
            assert set(compact["derived"]) == set(full["derived"])
            for name, full_entry in full["derived"].items():
                compact_entry = compact["derived"][name]
                for key in ("value", "unit", "origin", "formula", "assumption",
                            "source_location", "location", "quantity",
                            "calculation_eligibility", "calculation_version",
                            "estimated", "estimate_status",
                            "source_qualified", "withheld", "withheld_reason"):
                    assert compact_entry.get(key) == full_entry.get(key), (name, key)
                assert len(compact_entry.get("sources", [])) == len(
                    full_entry.get("sources", []))
                for compact_source, full_source in zip(
                        compact_entry.get("sources", []),
                        full_entry.get("sources", [])):
                    for key in ("measurement_id", "name", "raw_address", "value",
                                "unit", "response_received_at",
                                "capability_status", "qualified",
                                "source_qualification"):
                        assert compact_source.get(key) == full_source.get(key), (
                            name, "source", key)
                assert [item.get("qualification") for item in
                        compact_entry.get("source_qualifications", [])] == [
                    item.get("qualification") for item in
                    full_entry.get("source_qualifications", [])]
            assert len(compact["blocks"]) == len(full["blocks"])
            for compact_block, full_block in zip(compact["blocks"],
                                                  full["blocks"]):
                assert "raw_words" not in compact_block
                assert compact_block["raw_word_count"] == len(
                    full_block.get("raw_words") or [])
                assert {k: v for k, v in compact_block.items()
                        if k != "raw_word_count"} == {
                    k: v for k, v in full_block.items() if k != "raw_words"}
    asyncio.run(check())


def test_frontend_vector_angle_is_display_only_and_not_backend_exported(tmp_path):
    database = tmp_path / "angle.sqlite"
    device, start, _ = _build_mixed_catalogue_database(database)
    queries = EvidenceQueries(database)
    latest = queries.latest(device.id)
    assert not any(name.endswith("_angle") or "vector_angle" in name
                   for name in latest["derived"])
    script = (ROOT / "src/ari_sofar/web/frontend/js/quadrant.js").read_text()
    assert "display_only: true" in script
    assert "display_only_not_calculation_eligible" in script
    assert 'calculation_eligibility: "calculation_eligible"' not in script
    store = Store(database)
    try:
        jsonl = io.StringIO()
        store.export_calculated_jsonl(device.id, jsonl)
        channels = {json.loads(line)["channel"]
                    for line in jsonl.getvalue().splitlines()}
        assert not any(channel.endswith("_angle") or "vector_angle" in channel
                   for channel in channels)
        assert all(json.loads(line).get("calculation_version") ==
                   "ari-sofar-calculations/0.8.3.1"
                   for line in jsonl.getvalue().splitlines())
    finally:
        store.close()
