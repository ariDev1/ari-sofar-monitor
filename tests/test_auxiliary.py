"""Synthetic-only research fixtures; none are physical inverter observations."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio
import math
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.auxiliary import (
    compare_auxiliary, counter_increment, decode_auxiliary, load_auxiliary,
    mask_self_bits_set, mask_supports, power_control_bits)
from ari_sofar.measurements import BlockResult
from ari_sofar.auxiliary_probe import bounded_investigation
from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries

CATALOGUE = Path(__file__).parents[1] / "registers/sofar_g3_aux_122.toml"


def definitions():
    return {d.id: d for d in load_auxiliary(CATALOGUE).definitions}


def test_read_only_documented_candidate_catalogue():
    catalog = load_auxiliary(CATALOGUE)
    assert catalog.id == "sofar_g3_aux_122_research"
    assert all(d.access in ("R", "RW") and d.applicability.startswith("unknown")
               for d in catalog.definitions)
    assert len({d.address for d in catalog.definitions}) == len(catalog.definitions)
    newer = load_auxiliary(CATALOGUE.with_name("sofar_g3_aux_122_candidate2.toml"))
    assert newer.version != catalog.version
    assert newer.definitions[:len(catalog.definitions)] == catalog.definitions
    assert {d.id for d in newer.definitions} - {d.id for d in catalog.definitions} == {
        "config_battery_mask", "pcc_measurement_source_mode",
        "internal_measurement_mask", "dc_bus_voltage"}
    firmware = load_auxiliary(CATALOGUE.with_name("sofar_g3_aux_122_candidate3.toml"))
    assert firmware.definitions[:len(newer.definitions)] == newer.definitions


def test_candidate5_adds_only_the_ct_ratio_definition():
    candidate4 = load_auxiliary(CATALOGUE.with_name("sofar_g3_aux_122_candidate4.toml"))
    candidate5 = load_auxiliary(CATALOGUE.with_name("sofar_g3_aux_122_candidate5.toml"))
    assert candidate5.version != candidate4.version
    assert candidate5.definitions[:len(candidate4.definitions)] == candidate4.definitions
    assert {d.id for d in candidate5.definitions} - {
        d.id for d in candidate4.definitions} == {"ct_ratio"}


def test_unknown_enum_and_revision_dependent_values_remain_numeric():
    defs = definitions()
    assert decode_auxiliary(defs["unbalanced_support"], [0])["interpretation"] == "disabled"
    assert decode_auxiliary(defs["unbalanced_support"], [1])["interpretation"] == "enabled"
    unknown = decode_auxiliary(defs["unbalanced_support"], [2])
    assert unknown == {"value": 2, "interpretation": None, "status": "unknown_enumeration"}
    assert decode_auxiliary(defs["energy_storage_mode"], [5])["status"] == "unknown_enumeration"
    assert decode_auxiliary(defs["export_limitation_mode"], [3])["status"] == "unknown_enumeration"


def test_signed_words_bounded_ascii_and_multiregister_energy():
    defs = definitions()
    assert decode_auxiliary(defs["reactive_power_setpoint"], [0xfffe])["value"] == -0.2
    assert decode_auxiliary(defs["battery_charge_daily"], [1, 0])["value"] == 655.36
    voltage = replace(defs["export_power_limit"], scale=0.1)
    assert str(decode_auxiliary(voltage, [6843])["value"]) == "684.3"
    serial = replace(defs["battery_charge_daily"], data_type="ASCII", count=3, scale=1)
    assert decode_auxiliary(serial, [0x5631, 0x3030, 0x3035])["value"] == "V10005"
    with pytest.raises(ValueError, match="Non-printable"):
        decode_auxiliary(serial, [0, 0, 0])
    with pytest.raises(ValueError, match="Missing"):
        decode_auxiliary(serial, [])
    fw = {d.id: d for d in load_auxiliary(
        CATALOGUE.with_name("sofar_g3_aux_122_candidate3.toml")).definitions}
    assert decode_auxiliary(fw["dsp_master_firmware"],
                            [0x3056, 0x3131, 0x3233, 0x3531])["value"] == "V112351"
    assert decode_auxiliary(fw["modbus_protocol_version"], [0x0136])["value"] == "01.36"
    with pytest.raises(ValueError, match="Invalid BCD"):
        decode_auxiliary(fw["modbus_protocol_version"], [0x01A6])


def test_mask_word_order_and_common_revision_bit_fields():
    # Published V1.22 example, sheet 11: 0x1038 supported, 0x1020 not.
    words = (0x41ff, 0x63fe, 0x001e, 0xffff)
    assert decode_auxiliary(definitions()["config_basic_mask"], words)["value"] == (
        "0x41FF63FE001EFFFF")
    assert mask_supports(words, 0x1000, 0x1038)
    assert not mask_supports(words, 0x1000, 0x1020)
    assert mask_supports((0, 0, 0, 1), 0x1000, 0x1000)
    assert power_control_bits(0b10111) == {
        "active_enabled": True, "reactive_enabled": True,
        "reactive_mode": "PF", "uninterpreted_bits": 0b10000}


def test_mask_self_bits_are_required_before_individual_bits():
    # base+0..base+3 must all be set for the mask to be usable.
    assert mask_self_bits_set((0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF), 0x0480)
    assert mask_self_bits_set((0x0000, 0x0000, 0xFFFF, 0xFFFF), 0x0480)
    # Self-bits clear while other bits are set: capability stays unknown.
    assert not mask_self_bits_set((0xFFFF, 0xFFFF, 0xFFFF, 0xFFF0), 0x0480)
    assert not mask_self_bits_set((0xFFFF, 0xFFFF, 0xFFFF, 0x0000), 0x0480)


def test_comparison_requires_validated_shared_definition():
    one = {"status": "success", "parameter_id": "unbalanced_support",
           "unit": "mode", "definition_key": "revision:1",
           "semantic_status": "validated", "value": 0}
    two = {**one, "value": 1}
    assert compare_auxiliary(one, two) == "different"
    assert compare_auxiliary(one, one) == "identical"
    assert compare_auxiliary(one, {**two, "definition_key": "revision:2"}) == "not_comparable"
    assert compare_auxiliary(one, {**two, "semantic_status": "documented_unverified"}) == "semantics_unverified"
    assert compare_auxiliary(one, {**two, "status": "unsupported"}) == "unavailable"
    assert compare_auxiliary(one, None) == "not_acquired"


def test_counter_endpoints_and_reset_or_rollover_never_assumed():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    one = {"timestamp": t, "value": 4, "unit": "kWh",
           "parameter_id": "battery_charge_daily", "definition_key": "v1.22"}
    two = {**one, "timestamp": t + timedelta(seconds=10), "value": 5}
    assert counter_increment(one, two)["difference"] == 1
    reset = counter_increment(two, {**one, "timestamp": t + timedelta(seconds=20)},
                              modulus=65536)
    assert reset["state"] == "reset_or_rollover_unresolved"
    assert reset["difference"] == -1
    assert counter_increment(one, {**two, "definition_key": "other"})["state"] == "not_comparable"


def test_schema_v5_additive_migration_and_repeated_snapshot_raw_evidence(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    store = Store(path)
    store.begin_cycle("old", "device-test", "t", "legacy", "0.1.0", "decoder")
    store.finish_cycle("old", "t")
    original = store.db.execute("SELECT * FROM cycles").fetchall()
    store.db.execute("UPDATE schema_info SET version=5")
    store.db.execute("DROP TABLE auxiliary_values")
    store.db.execute("DROP TABLE auxiliary_blocks")
    store.db.execute("DROP TABLE auxiliary_snapshots")
    store.db.commit()
    store.close()
    store = Store(path)
    assert store.db.execute("SELECT * FROM cycles").fetchall() == original
    now = datetime.now(timezone.utc)
    for snap in ("snapshot-a", "snapshot-b"):
        store.begin_auxiliary(snap, "device-test", "settings", now.isoformat(),
                              "candidate", "0.3.0", "aux-decoder")
        block = BlockResult("unbalanced_support", 0x1038, 1, now, now, 12, (0,),
                            "success")
        bid = store.add_auxiliary_block(snap, "unbalanced_support", block)
        assert json.loads(store.db.execute(
            "SELECT raw_words_json FROM auxiliary_blocks WHERE block_id=?",
            (bid,)).fetchone()[0]) == [0]
        store.add_auxiliary_value(bid, 0, "mode", "disabled",
                                  "documented_unverified", "protocol sheet row 527",
                                  "aux-decoder")
        store.finish_auxiliary(snap, now.isoformat())
    assert store.db.execute("SELECT count(*) FROM auxiliary_blocks").fetchone()[0] == 2
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    store.close()


def test_bounded_probe_preserves_electrical_cycles_and_never_reads_masked_register(tmp_path):
    root = Path(__file__).parents[1]
    device = replace(get_device(load_settings(root / "config.example.toml"), "inverter_lab"),
                     poll_interval=0.07)
    class ReadOnly:
        def __init__(self):
            self.requests = []
        def read_holding_registers(self, address, count):
            self.requests.append((address, count))
            if address == 0x1000:
                # Validity mask: self-bits set; only 0x1038, not 0x1035.
                return [0x0100, 0, 0, 0x000F]
            return [0] * count
        def disconnect(self):
            pass
        def write_register(self, *_):
            raise AssertionError("A write must never happen")
    transport = ReadOnly()
    store = Store(tmp_path / "synthetic-probe.sqlite")
    electrical = load_catalogue(root / "registers/sofar_hyd_g3.toml")
    auxiliary = load_auxiliary(CATALOGUE)
    sid, results = bounded_investigation(
        device, transport, electrical, auxiliary, store,
        ids=("config_basic_mask", "parallel_control", "unbalanced_support"),
        min_slack=0.005)
    assert results == [("config_basic_mask", "success"),
                       ("parallel_control", "unsupported_by_mask"),
                       ("unbalanced_support", "success")]
    assert (0x1035, 1) not in transport.requests
    assert (0x1038, 1) in transport.requests
    assert len(transport.requests) == 3 * 3 + 2
    assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 3
    assert store.db.execute("SELECT raw_words_json FROM auxiliary_blocks "
                            "WHERE snapshot_id=? AND parameter_id='unbalanced_support'",
                            (sid,)).fetchone()[0] == "[0]"
    assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(ValueError, match="allowlist"):
        bounded_investigation(device, transport, electrical, auxiliary, store,
                              ids=("unreviewed_register",), min_slack=0.005)
    store.close()


def test_read_only_snapshot_api_never_creates_requests(tmp_path, monkeypatch):
    root = Path(__file__).parents[1]
    example = load_settings(root / "config.example.toml")
    settings = replace(example, devices=tuple(replace(d, enabled=True)
                                               for d in example.devices))
    database = tmp_path / "api.sqlite"
    store = Store(database)
    now = datetime.now(timezone.utc)
    store.begin_auxiliary("synthetic-one", "inverter_home", "settings",
                          now.isoformat(), "candidate", "0.3.0", "synthetic-decoder")
    bid = store.add_auxiliary_block("synthetic-one", "unbalanced_support",
                                    BlockResult("unbalanced_support", 0x1038, 1, now,
                                                now, 12, (1,), "success"))
    store.add_auxiliary_value(bid, 1, "mode", "enabled", "documented_unverified",
                              "synthetic document", "synthetic-decoder")
    store.finish_auxiliary("synthetic-one", now.isoformat())
    store.begin_auxiliary("synthetic-two", "inverter_lab", "settings",
                          now.isoformat(), "candidate", "0.3.0", "synthetic-decoder")
    bid = store.add_auxiliary_block("synthetic-two", "unbalanced_support",
                                    BlockResult("unbalanced_support", 0x1038, 1, now,
                                                now, 12, (0,), "success"))
    store.add_auxiliary_value(bid, 0, "mode", "disabled", "documented_unverified",
                              "synthetic document", "synthetic-decoder")
    store.finish_auxiliary("synthetic-two", now.isoformat())
    store.close()
    electrical = load_catalogue(root / "registers/sofar_hyd_g3.toml")
    async def check():
        async with TestClient(TestServer(create_app(
                settings, {d.id: electrical for d in settings.devices}, database,
                start_workers=False))) as client:
            response = await client.get(
                "/api/v1/devices/inverter_home/auxiliary/snapshots")
            assert response.status == 200
            assert len((await response.json())["snapshots"]) == 1
            response = await client.get(
                "/api/v1/devices/inverter_home/auxiliary/snapshots/synthetic-one")
            data = await response.json()
            assert data["blocks"][0]["raw_words"] == [1]
            assert data["blocks"][0]["decoder_version"] == "synthetic-decoder"
            response = await client.get("/api/v1/auxiliary/comparison")
            comparison = await response.json()
            support = next(p for p in comparison["parameters"]
                           if p["parameter_id"] == "unbalanced_support")
            assert support["comparison"] == "semantics_unverified"
            assert support["observed_raw_relation"] == "different_original_words"
            assert comparison["physical_request"] is False
            monkeypatch.setattr(
                "ari_sofar.web.routes.AUXILIARY_COMPARISON_CATALOGUE",
                "registers/absent-private-catalogue.toml")
            fallback = await (await client.get(
                "/api/v1/auxiliary/comparison")).json()
            stored = next(p for p in fallback["parameters"]
                          if p["parameter_id"] == "unbalanced_support")
            assert stored["category"] == "historical_definition_only"
            assert stored["observed_raw_relation"] == "different_original_words"
            response = await client.post("/api/v1/auxiliary/comparison")
            assert response.status == 405
    asyncio.run(check())


def test_counter_increment_api_is_device_scoped_and_read_only(tmp_path):
    root = Path(__file__).parents[1]
    example = load_settings(root / "config.example.toml")
    settings = replace(example, devices=tuple(replace(d, enabled=True)
                                               for d in example.devices))
    database = tmp_path / "counter-api.sqlite"
    store = Store(database)
    at = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    for index, raw in enumerate((74, 75), start=1):
        when = at + timedelta(minutes=index)
        sid = f"counter-{index}"
        store.begin_auxiliary(sid, "inverter_home", "counters", when.isoformat(),
                              "candidate", "0.3.0", "synthetic-decoder")
        bid = store.add_auxiliary_block(sid, "battery_charge_daily",
                                        BlockResult("battery_charge_daily", 0x0694, 2,
                                                    when, when, 1, (0, raw), "success"))
        store.add_auxiliary_value(bid, float(Decimal(raw) * Decimal("0.01")),
                                  "kWh", None, "documented_unverified",
                                  "synthetic same definition", "synthetic-decoder")
        store.finish_auxiliary(sid, when.isoformat())
    store.close()
    electrical = load_catalogue(root / "registers/sofar_hyd_g3.toml")

    async def check():
        async with TestClient(TestServer(create_app(
                settings, {d.id: electrical for d in settings.devices}, database,
                start_workers=False))) as client:
            base = "/api/v1/devices/inverter_home/auxiliary/counter-increments"
            response = await client.get(base, params={
                "start_snapshot": "counter-1", "end_snapshot": "counter-2"})
            assert response.status == 200
            result = await response.json()
            assert result["calculation"] == "decimal_difference_of_stored_endpoints"
            assert result["increments"][0]["difference"] == "0.01"
            assert result["increments"][0]["start_raw_words"] == [0, 74]
            assert result["increments"][0]["state"] == (
                "observed_increment_semantics_unverified")
            assert (await client.get(base)).status == 400
            assert (await client.get(base, params={
                "start_snapshot": "counter-1", "end_snapshot": "missing"})).status == 404
            assert (await client.get(
                "/api/v1/devices/inverter_lab/auxiliary/counter-increments",
                params={"start_snapshot": "counter-1", "end_snapshot": "counter-2"}
            )).status == 404
            assert (await client.post(base)).status == 405

    asyncio.run(check())


def test_new_catalogue_preserves_old_identity_and_detects_observed_state_edge(tmp_path):
    root = Path(__file__).parents[1]
    old = load_catalogue(root / "registers/sofar_hyd_g3.toml")
    new = load_catalogue(root / "registers/sofar_hyd_g3_v03.toml")
    assert new.id != old.id and new.version != old.version
    assert new.definitions == old.definitions
    assert new.at(0x0404).id == "inverter_operating_state"
    device = get_device(load_settings(root / "config.example.toml"), "inverter_lab")
    class StateTransport:
        def __init__(self):
            self.state = 0
        def read_holding_registers(self, address, count):
            return [self.state] if address == 0x0404 else [0] * count
        def disconnect(self):
            pass
    transport = StateTransport()
    store = Store(tmp_path / "transitions.sqlite")
    acquire_cycle(device, transport, new, store)
    transport.state = 2
    acquire_cycle(device, transport, new, store)
    store.close()
    now = datetime.now(timezone.utc)
    result = EvidenceQueries(tmp_path / "transitions.sqlite").operating_transitions(
        device.id, (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=1)).isoformat())
    assert len(result["transitions"]) == 1
    edge = result["transitions"][0]
    assert edge["previous_state"]["raw_words"] == [0]
    assert edge["first_observed_state"]["raw_words"] == [2]
    assert edge["physical_transition_time"] is None
    for key in ("previous_completed_cycle", "first_observed_completed_cycle"):
        assert len(edge[key]["blocks"]) == 4
        assert len(edge[key]["measurements"]) == 50
    assert old.at(0x0404) is not None  # documented, but not part of old schedule


def test_operating_transitions_route_is_bounded_and_exact(tmp_path):
    root = Path(__file__).parents[1]
    example = load_settings(root / "config.example.toml")
    settings = replace(example, devices=tuple(replace(d, enabled=True)
                                               for d in example.devices))
    new = load_catalogue(root / "registers/sofar_hyd_g3_v03.toml")
    device = get_device(settings, "inverter_lab")
    class StateTransport:
        state = 0
        def read_holding_registers(self, address, count):
            return [self.state] if address == 0x0404 else [0] * count
        def disconnect(self):
            pass
    transport = StateTransport()
    database = tmp_path / "transition-api.sqlite"
    store = Store(database)
    acquire_cycle(device, transport, new, store)
    transport.state = 2
    acquire_cycle(device, transport, new, store)
    store.close()
    now = datetime.now(timezone.utc)

    async def check():
        async with TestClient(TestServer(create_app(
                settings, {d.id: new for d in settings.devices}, database,
                start_workers=False))) as client:
            base = f"/api/v1/devices/{device.id}/operating-transitions"
            params = {"start": (now - timedelta(minutes=1)).isoformat(),
                      "end": (now + timedelta(minutes=1)).isoformat()}
            response = await client.get(base, params=params)
            assert response.status == 200
            data = await response.json()
            assert len(data["transitions"]) == 1
            assert data["transitions"][0]["physical_transition_time"] is None
            assert (await client.get(base, params={
                "start": (now - timedelta(minutes=61)).isoformat(),
                "end": (now + timedelta(minutes=1)).isoformat()})).status == 400
            assert (await client.get(base, params={
                "start": params["end"], "end": params["start"]})).status == 400
            assert (await client.get(base, params={
                "start": "2026-12-11T12:00:00", "end": params["end"]})).status == 400

    asyncio.run(check())


def test_backend_counter_increments_keep_exact_endpoints_and_reset_unknown(tmp_path):
    database = tmp_path / "counters.sqlite"
    store = Store(database)
    at = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    for index, raw in enumerate((74, 75, 4), start=1):
        when = at + timedelta(minutes=index)
        sid = f"synthetic-{index}"
        store.begin_auxiliary(sid, "device", "counters", when.isoformat(),
                              "candidate", "0.3.0", "synthetic-decoder")
        bid = store.add_auxiliary_block(sid, "battery_charge_daily",
                                        BlockResult("battery_charge_daily", 0x0694, 2,
                                                    when, when, 1, (0, raw), "success"))
        store.add_auxiliary_value(bid, float(Decimal(raw) * Decimal("0.01")),
                                  "kWh", None, "documented_unverified",
                                  "synthetic same definition", "synthetic-decoder")
        store.finish_auxiliary(sid, when.isoformat())
    store.close()
    queries = EvidenceQueries(database)
    first = queries.auxiliary_counter_increments("device", "synthetic-1", "synthetic-2")
    observation = first["increments"][0]
    assert observation["state"] == "observed_increment_semantics_unverified"
    assert observation["difference"] == "0.01"
    assert observation["start_raw_words"] == [0, 74]
    assert observation["end_raw_words"] == [0, 75]
    assert observation["duration_seconds"] == 60
    reset = queries.auxiliary_counter_increments("device", "synthetic-2", "synthetic-3")
    assert reset["increments"][0]["state"] == "reset_or_rollover_unresolved"
    assert reset["increments"][0]["difference"] == "-0.71"


def test_backend_counter_policy_preserves_compatibility_rules(tmp_path):
    database = tmp_path / "counters-policy.sqlite"
    store = Store(database)

    def add(snapshot, when, raw, *, catalogue_version="1", unit="kWh",
            definition_source="synthetic definition", decoder="counter-decoder"):
        store.begin_auxiliary(snapshot, "device", "counters", when.isoformat(),
                              "counter-catalogue", catalogue_version, decoder)
        block = store.add_auxiliary_block(
            snapshot, "battery_charge_daily",
            BlockResult("battery_charge_daily", 0x0694, 2, when, when, 1,
                        (0, raw), "success"))
        store.add_auxiliary_value(block, float(Decimal(raw) * Decimal("0.01")),
                                  unit, None, "documented_unverified",
                                  definition_source, decoder)
        store.finish_auxiliary(snapshot, when.isoformat())

    add("late", datetime(2026, 12, 11, 23, 59, tzinfo=timezone.utc), 74)
    add("early", datetime(2026, 12, 12, 0, 1, tzinfo=timezone.utc), 75)
    add("next-version", datetime(2026, 12, 12, 0, 3, tzinfo=timezone.utc), 76,
        catalogue_version="2")
    add("different-unit", datetime(2026, 12, 12, 0, 5, tzinfo=timezone.utc), 77,
        unit="Wh")
    store.close()
    queries = EvidenceQueries(database)
    expected_keys = {
        "parameter_id", "start_block_id", "end_block_id", "start_raw_words",
        "end_raw_words", "start_value", "end_value", "unit",
        "start_observed_at", "end_observed_at", "difference",
        "duration_seconds", "state"}
    boundary = queries.auxiliary_counter_increments("device", "late", "early")
    observation = boundary["increments"][0]
    # Existing keys are preserved; continuity/timezone fields are additive.
    assert expected_keys <= set(observation)
    assert observation["state"] == "daily_reset_boundary"
    assert observation["difference"] is None
    assert observation["daily_boundary_basis"] == "utc_acquisition_date"
    assert observation["daily_boundary_status"] == (
        "diagnostic_utc_date_comparison_not_confirmed_inverter_reset")
    assert observation["confirmed_inverter_local_reset_boundary"] is False
    assert observation["reset_timezone_status"] == "unresolved"
    assert "timezone is not documented" in observation["reset_timezone_note"]
    assert observation["continuity"]["continuous_increment_verified"] is False
    versioned = queries.auxiliary_counter_increments("device", "early", "next-version")
    assert versioned["increments"][0]["state"] == "not_comparable"
    units = queries.auxiliary_counter_increments("device", "next-version",
                                                 "different-unit")
    assert units["increments"][0]["state"] == "not_comparable"
    same = queries.auxiliary_counter_increments("device", "late", "early")
    assert same["calculation"] == "decimal_difference_of_stored_endpoints"


def test_counter_daily_boundary_uses_an_explicit_utc_basis():
    from ari_sofar.counters import compare_counter_endpoints

    def endpoint(value, timestamp):
        return {"parameter_id": "battery_charge_daily", "block_id": value,
                "outcome": "success", "raw_words": [0, value], "value": value,
                "unit": "kWh", "definition_source": "synthetic definition",
                "decoder_version": "counter-decoder",
                "response_received_at": timestamp}

    snapshot = {"catalogue_id": "counter-catalogue", "catalogue_version": "1"}
    same_utc_day = compare_counter_endpoints(
        earlier_snapshot=snapshot, later_snapshot=snapshot,
        first=endpoint(10, "2026-12-12T00:30:00+02:00"),
        last=endpoint(11, "2026-12-12T01:30:00+02:00"))
    # Both are 2026-12-11 in UTC; the local +02:00 date is the same.
    assert same_utc_day["state"] == "observed_increment_semantics_unverified"
    utc_boundary = compare_counter_endpoints(
        earlier_snapshot=snapshot, later_snapshot=snapshot,
        first=endpoint(10, "2026-12-12T01:30:00+02:00"),
        last=endpoint(11, "2026-12-12T02:30:00+02:00"))
    # The UTC date changes even though the +02:00 local date does not.
    assert utc_boundary["state"] == "daily_reset_boundary"
    assert utc_boundary["daily_boundary_basis"] == "utc_acquisition_date"
    assert utc_boundary["daily_boundary_status"] == (
        "diagnostic_utc_date_comparison_not_confirmed_inverter_reset")
    assert utc_boundary["confirmed_inverter_local_reset_boundary"] is False
    assert utc_boundary["reset_timezone_status"] == "unresolved"


def test_backend_counter_intermediate_resets_and_failures_are_reported(tmp_path):
    database = tmp_path / "counter-intermediate.sqlite"
    store = Store(database)
    base = datetime(2026, 12, 12, 10, tzinfo=timezone.utc)

    def add(snapshot, minute, value, *, parameter="battery_charge_daily",
            outcome="success", definition="synthetic definition"):
        when = base + timedelta(minutes=minute)
        store.begin_auxiliary(snapshot, "device", "counters", when.isoformat(),
                              "counter-catalogue", "1", "counter-decoder")
        block = store.add_auxiliary_block(
            snapshot, parameter,
            BlockResult(parameter, 0x0694, 2, when, when, 1,
                        (0, int(value * 100)), outcome))
        if outcome == "success":
            store.add_auxiliary_value(block, float(value), "kWh", None,
                                      "documented_unverified", definition,
                                      "counter-decoder")
        store.finish_auxiliary(snapshot, when.isoformat())

    add("charge-start", 0, 10.0)
    add("charge-reset", 1, 1.0)
    add("charge-end", 2, 12.0)
    add("discharge-start", 0, 5.0, parameter="battery_discharge_daily")
    add("discharge-failure", 1, 0.0, parameter="battery_discharge_daily",
        outcome="communication_error")
    add("discharge-incompatible", 2, 6.5, parameter="battery_discharge_daily",
        definition="different definition")
    add("discharge-end", 3, 7.0, parameter="battery_discharge_daily")
    store.close()
    queries = EvidenceQueries(database)
    reset = queries.auxiliary_counter_increments(
        "device", "charge-start", "charge-end")["increments"][0]
    # The endpoint difference (+2) is preserved but is not continuous energy.
    assert reset["state"] == "observed_increment_semantics_unverified"
    assert reset["difference"] == "2.0"
    assert reset["continuity"]["status"] == "intermediate_reset_observed"
    assert reset["continuity"]["intermediate_reset_count"] == 1
    assert reset["continuity"]["continuous_increment_verified"] is False
    failed = queries.auxiliary_counter_increments(
        "device", "discharge-start", "discharge-incompatible")["increments"][0]
    assert failed["continuity"]["status"] == "intermediate_failure_observed"
    assert failed["continuity"]["intermediate_failed_blocks"] == 1
    incompatible = queries.auxiliary_counter_increments(
        "device", "discharge-failure", "discharge-end")["increments"][0]
    assert incompatible["continuity"]["status"] == (
        "intermediate_incompatible_identity")
    assert incompatible["continuity"]["intermediate_incompatible_identities"] == 1


def _f32_definition(scale=1.0):
    from ari_sofar.auxiliary import AuxiliaryDefinition
    return AuxiliaryDefinition(
        id="f32", category="meter", address=0x2006, count=2,
        data_type="F32", scale=scale, unit="V", access="R",
        source="test", applicability="test", enum={}, sentinels={})


def test_f32_uses_high_word_first_and_marks_unverified():
    whole = _f32_definition()
    decoded = decode_auxiliary(whole, (0x4366, 0x0000))
    assert decoded == {"value": 230.0, "interpretation": None,
                       "status": "documented_unverified"}
    assert decode_auxiliary(whole, (0xC366, 0x0000))["value"] == -230.0
    assert decode_auxiliary(whole, (0x3FC0, 0x0000))["value"] == 1.5
    assert decode_auxiliary(_f32_definition(0.1), (0x4366, 0x0000))["value"] == 23.0
    assert decode_auxiliary(_f32_definition(0.1), (0xC366, 0x0000))["value"] == -23.0


def test_f32_preserves_signed_zero():
    plus_zero = decode_auxiliary(_f32_definition(), (0x0000, 0x0000))["value"]
    minus_zero = decode_auxiliary(_f32_definition(), (0x8000, 0x0000))["value"]
    assert plus_zero == 0.0 and math.copysign(1.0, plus_zero) == 1.0
    assert minus_zero == 0.0 and math.copysign(1.0, minus_zero) == -1.0
    scaled = decode_auxiliary(_f32_definition(0.1), (0x8000, 0x0000))["value"]
    assert scaled == 0.0 and math.copysign(1.0, scaled) == -1.0


def test_f32_rejects_non_finite_values_and_invalid_inputs():
    for words in ((0x7FC0, 0x0000), (0x7F80, 0x0000), (0xFF80, 0x0000)):
        with pytest.raises(ValueError):
            decode_auxiliary(_f32_definition(), words)
    with pytest.raises(ValueError):
        decode_auxiliary(_f32_definition(), (0x4366,))  # wrong count
    with pytest.raises(ValueError):
        decode_auxiliary(_f32_definition(), (0x4366, 0x0000, 0x0000))
    with pytest.raises(ValueError):
        decode_auxiliary(_f32_definition(), (0x10000, 0x0000))  # invalid word
    with pytest.raises(ValueError):
        decode_auxiliary(_f32_definition(float("inf")), (0x4366, 0x0000))
    with pytest.raises(ValueError):
        decode_auxiliary(_f32_definition(float("nan")), (0x4366, 0x0000))
    # Finite raw value whose scaled result overflows.
    with pytest.raises(ValueError):
        decode_auxiliary(_f32_definition(1e300), (0x7F7F, 0xFFFF))


def test_chint_dtsu666_catalogue_is_research_only():
    meter = load_auxiliary(Path(__file__).parents[1] /
                           "registers/chint_dtsu666_research.toml")
    assert meter.id == "chint_dtsu666_research"
    assert meter.version == "0.1.0-candidate2"
    assert len(meter.definitions) == 32
    assert all(d.access == "R" for d in meter.definitions)
    assert all((d.data_type == "F32" and d.count == 2) or
               (d.data_type in ("U16", "I16") and d.count == 1)
               for d in meter.definitions)
    by_id = {d.id: d for d in meter.definitions}
    assert by_id["grid_voltage_ua"].address == 0x2006
    assert by_id["grid_reactive_power_total"].address == 0x201A
    assert by_id["grid_power_factor_total"].address == 0x202A
    assert by_id["grid_frequency"].address == 0x2044
    assert by_id["reactive_energy_q4"].address == 0x1050
    assert by_id["active_energy_positive_total"].address == 0x101E
    assert by_id["active_energy_negative_total"].address == 0x1028
    assert by_id["meter_ct_ratio"].address == 0x0006
    assert by_id["meter_pt_ratio"].scale == 0.1
    assert by_id["meter_wiring_mode"].enum[0] == "three_phase_four_wire"
    assert "not read-authorized" in by_id["grid_voltage_ua"].applicability
    # The manual's register table is secondary-side data; ratios must be read
    # before any primary-side claim.
    assert "secondary-side" in by_id["grid_voltage_ua"].applicability
    assert "UrAt" in by_id["grid_voltage_ua"].applicability
    assert "IrAt" in by_id["grid_current_ia"].applicability
    assert "IrAt x (UrAt x 0.1)" in by_id["grid_active_power_total"].applicability
    assert "dimensionless" in by_id["grid_power_factor_total"].applicability
    # The dynamic CT/PT correction is applied once; UrAt already encodes x0.1
    # and must not be combined with a second x0.1 factor.
    voltage_note = by_id["grid_voltage_uab"].applicability
    assert "applied once" in voltage_note
    assert voltage_note.count("(UrAt x 0.1)") == 1 and "x 0.1 x" not in voltage_note
    assert "applied once each" in by_id["grid_active_power_total"].applicability


def test_dc_bus_research_definition_and_mask_support():
    path = Path(__file__).parents[1] / "registers/sofar_g3_aux_122_candidate2.toml"
    catalogue = load_auxiliary(path)
    definition = {item.id: item for item in catalogue.definitions}[
        "dc_bus_voltage"]
    assert definition.address == 0x06CC
    assert definition.count == 1 and definition.data_type == "U16"
    assert definition.scale == 0.1 and definition.unit == "V"
    assert definition.access == "R"
    # Stored internal mask words [0, 504, 1, 65535] support 0x06CC but not
    # 0x06ED; the tested DC-bus words decode to 684.3 V and 669.8 V.
    mask = (0, 504, 1, 65535)
    assert mask_supports(mask, 0x06C0, 0x06CC)
    assert not mask_supports(mask, 0x06C0, 0x06ED)
    assert decode_auxiliary(definition, [6843])["value"] == 684.3
    assert decode_auxiliary(definition, [6698])["value"] == 669.8


def test_auxiliary_catalogue_rejects_non_finite_scale(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text('''catalogue_id = "bad"
version = "0.0.1"

[[register]]
id = "bad"
category = "test"
address = 0x1000
count = 1
data_type = "U16"
scale = inf
unit = "raw"
access = "R"
function_code = 3
source = "test"
applicability = "test"
''')
    with pytest.raises(ValueError):
        load_auxiliary(path)


def test_auxiliary_serial_is_redacted_for_all_snapshot_kinds_and_comparison(
        tmp_path):
    root = Path(__file__).parents[1]
    example = load_settings(root / "config.example.toml")
    settings = replace(example, devices=tuple(replace(d, enabled=True)
                                               for d in example.devices))
    database = tmp_path / "serial-redaction.sqlite"
    store = Store(database)
    now = datetime.now(timezone.utc)
    for device_id, snapshot_id, words in (
            ("inverter_home", "synthetic-home", (0x5631, 0x3030, 0x3035,
                                                 0x3030, 0x3030, 0x3030, 0x3030)),
            ("inverter_lab", "synthetic-lab", (0x5631, 0x3030, 0x3035,
                                               0x3030, 0x3030, 0x3030, 0x3031))):
        store.begin_auxiliary(
            snapshot_id, device_id, "device_metadata", now.isoformat(),
            "candidate3", "0.0.0", "synthetic-decoder")
        bid = store.add_auxiliary_block(
            snapshot_id, "inverter_serial_14",
            BlockResult("inverter_serial_14", 0x0445, 7, now, now, 12,
                        words, "success"))
        store.add_auxiliary_value(
            bid, "SERIAL-VALUE", "identifier", "SERIAL-VALUE",
            "documented_unverified", "private", "synthetic-decoder")
        store.finish_auxiliary(snapshot_id, now.isoformat())
    store.close()
    electrical = load_catalogue(root / "registers/sofar_hyd_g3.toml")

    async def check():
        async with TestClient(TestServer(create_app(
                settings, {d.id: electrical for d in settings.devices}, database,
                start_workers=False))) as client:
            for snapshot_id in ("synthetic-home", "synthetic-lab"):
                response = await client.get(
                    f"/api/v1/devices/"
                    f"{'inverter_home' if snapshot_id.endswith('home') else 'inverter_lab'}"
                    f"/auxiliary/snapshots/{snapshot_id}")
                assert response.status == 200
                data = await response.json()
                serial = next(b for b in data["blocks"]
                              if b["parameter_id"] == "inverter_serial_14")
                assert serial["raw_words"] is None
                assert serial["value"] is None
                assert serial["interpretation"] is None
            comparison = await (await client.get(
                "/api/v1/auxiliary/comparison")).json()
            serial_row = next(
                row for row in comparison["parameters"]
                if row["parameter_id"] == "inverter_serial_14")
            for device_id in ("inverter_home", "inverter_lab"):
                assert serial_row[device_id]["raw_words"] is None
                assert serial_row[device_id]["value"] is None
                assert serial_row[device_id]["interpretation"] is None
            assert "SERIAL-VALUE" not in str(comparison)
    asyncio.run(check())
