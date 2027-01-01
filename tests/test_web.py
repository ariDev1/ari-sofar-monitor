import asyncio
import base64
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import io
from pathlib import Path
import sqlite3
import threading
import time

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.routes import _metadata
from ari_sofar.web.queries import derived
from ari_sofar.web.capability import internal_status
from ari_sofar.web.queries import EvidenceQueries
from ari_sofar.web.ownership import (ServiceOwnership, ServiceOwnershipError,
                                     owning_process, service_active)
from ari_sofar.web.keys import RUNTIME

ROOT = Path(__file__).parents[1]
CAT = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
OTHER = replace(DEVICE, id="independent", address="192.0.2.19", logger_serial=987654)


def test_historical_q_capability_uses_its_own_block_only(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        blocks = db.execute("""SELECT block_id,raw_words_json FROM blocks
            WHERE device_id=? AND name='ac' ORDER BY block_id""",
            (DEVICE.id,)).fetchall()
        assert len(blocks) == 2
        supported_words = json.loads(blocks[0][1])
        supported_words[:4] = [0xffff] * 4
        db.execute("UPDATE blocks SET raw_words_json=? WHERE block_id=?",
                   (json.dumps(supported_words), blocks[0][0]))
        # Older blocks without mask words must remain unknown, not inherit
        # either the current mask or the mask of the other stored cycle.
        unknown_words = json.loads(blocks[1][1])
        db.execute("UPDATE blocks SET raw_words_json=?,start_address=? WHERE block_id=?",
                   (json.dumps(unknown_words[4:46]), 0x0484, blocks[1][0]))
        start = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        end = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    samples = EvidenceQueries(database).series(
        DEVICE.id, "inverter_reactive_power_total", start, end, 10)["samples"]
    assert [s["capability_status"] for s in samples] == ["supported", "unknown"]
    assert all(s["value"] == 0 and s["raw_words"] == [0] for s in samples)
    unsupported = EvidenceQueries(database).series(
        OTHER.id, "inverter_reactive_power_total", start, end, 10)["samples"]
    assert len(unsupported) == 1
    assert unsupported[0]["capability_status"] == "unsupported"
    assert unsupported[0]["value"] == 0 and unsupported[0]["raw_words"] == [0]


def test_configured_battery_capacity_is_device_specific():
    home = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    assert _metadata(home)["battery_capacity_kwh"] is None
    assert _metadata(DEVICE)["battery_capacity_kwh"] is None
    assert _metadata(home)["battery_capacity_source"] is None


def test_backend_calculated_pf_preserves_unexpected_value_and_sources():
    rows = [{"name": name, "value": value, "measurement_id": index,
             "block_id": 7, "response_received_at": "2026-01-01T00:00:00+00:00"}
            for index, (name, value) in enumerate((
                ("ac_voltage_l1", 10), ("inverter_current_l1", 1),
                ("inverter_active_power_l1", 20)), start=1)]
    result = derived(rows)["inverter_calculated_pf_l1"]
    assert result["value"] == 2
    assert result["outside_expected_range"]
    assert {source["measurement_id"] for source in result["sources"]} == {1, 2, 3}
    assert "inverter_calculated_pf_l1" not in derived([
        {**row, "block_id": 8 if row["name"] == "inverter_current_l1" else 7}
        for row in rows])


def test_diagnostic_unsupported_phase_power_is_separate_from_qualified_calculations():
    base = {"block_id": 7, "response_received_at": "2026-01-01T00:00:00+00:00"}
    rows = [
        {**base, "name": "ac_voltage_l1", "value": 230.0,
         "measurement_id": 1, "capability_status": "supported"},
        {**base, "name": "inverter_current_l1", "value": 2.0,
         "measurement_id": 2, "capability_status": "supported"},
        {**base, "name": "inverter_active_power_l1", "value": 300.0,
         "measurement_id": 3, "capability_status": "unsupported",
         "diagnostic_display": True},
        {**base, "name": "inverter_reactive_power_l1", "value": 50.0,
         "measurement_id": 4, "capability_status": "unsupported"},
    ]
    result = derived(rows)
    assert "inverter_calculated_pf_l1" not in result
    assert "inverter_non_active_power_l1" not in result
    pf = result["inverter_diagnostic_pf_l1"]
    n = result["inverter_diagnostic_non_active_power_l1"]
    assert pf["diagnostic_only"] and pf["not_calculation_eligible"]
    assert pf["capability_status"] == "unsupported"
    assert pf["value"] == pytest.approx(300.0 / (230.0 * 2.0))
    assert n["diagnostic_only"] and n["not_calculation_eligible"]
    assert n["value"] == pytest.approx((460.0 ** 2 - 300.0 ** 2) ** 0.5)
    assert n["p_exceeds_s"] is False
    assert result["inverter_diagnostic_non_active_power_l1"]["sources"][0][
        "measurement_id"] == 3


def test_diagnostic_unsupported_phase_power_preserves_inconsistent_triangle():
    base = {"block_id": 7, "response_received_at": "2026-01-01T00:00:00+00:00"}
    result = derived([
        {**base, "name": "ac_voltage_l1", "value": 100.0,
         "measurement_id": 1, "capability_status": "supported"},
        {**base, "name": "inverter_current_l1", "value": 1.0,
         "measurement_id": 2, "capability_status": "supported"},
        {**base, "name": "inverter_active_power_l1", "value": 200.0,
         "measurement_id": 3, "capability_status": "unsupported",
         "diagnostic_display": True},
    ])
    n = result["inverter_diagnostic_non_active_power_l1"]
    assert n["p_exceeds_s"] is True
    assert n["value"] is None
    assert result["inverter_diagnostic_pf_l1"]["outside_expected_range"] is True


def test_unsupported_phase_q_is_not_summed_or_used_for_consistency():
    rows = [{"name": f"inverter_reactive_power_{phase}", "value": 0,
             "measurement_id": index, "block_id": 7,
             "response_received_at": "2026-01-01T00:00:00+00:00",
             "capability_status": "unsupported" if phase == "l2" else "supported"}
            for index, phase in enumerate(("l1", "l2", "l3"), start=1)]
    rows.append({**rows[0], "name": "inverter_reactive_power_total",
                 "measurement_id": 4, "value": 0, "capability_status": "supported"})
    assert "inverter_reactive_phase_sum" not in derived(rows)
    assert "inverter_reactive_difference" not in derived(rows)
    assert "inverter_apparent_power_total_from_pq" not in derived(
        [{**row, "capability_status": "unsupported"} if row["name"].endswith("_total")
         else row for row in rows] + [{
            "name": "inverter_active_power_total", "value": 10,
            "measurement_id": 5, "block_id": 7,
            "response_received_at": "2026-01-01T00:00:00+00:00"}])
    supported = [{**row, "capability_status": "supported"} for row in rows]
    assert derived(supported)["inverter_reactive_phase_sum"]["value"] == 0


def test_latest_mask_excludes_other_unsupported_aggregate_inputs(tmp_path):
    _, database = fixture(tmp_path)
    queries = EvidenceQueries(database)
    before = queries.latest(DEVICE.id)
    assert "inverter_active_phase_sum" in before["derived"]
    block_id = next(b["block_id"] for b in before["blocks"] if b["name"] == "ac")
    with sqlite3.connect(database) as db:
        words = json.loads(db.execute(
            "SELECT raw_words_json FROM blocks WHERE block_id=?", (block_id,)).fetchone()[0])
        words[:4] = [0, 0, 0, 0]
        db.execute("UPDATE blocks SET raw_words_json=? WHERE block_id=?",
                   (json.dumps(words), block_id))
    after = queries.latest(DEVICE.id)
    assert "inverter_active_phase_sum" not in after["derived"]
    assert "inverter_apparent_power_l1" not in after["derived"]
    original = next(m for m in after["measurements"] if m["name"] == "inverter_active_power_total")
    assert original["value"] == -20 and original["raw_words"] == [65534]


def test_cycle_endpoint_applies_the_same_mask_exclusions_as_latest(tmp_path):
    settings, database = fixture(tmp_path)
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT, OTHER.id: CAT},
                                                    database, start_workers=False))) as client:
            base = f"/api/v1/devices/{DEVICE.id}"
            latest = await (await client.get(f"{base}/latest")).json()
            cycle = await (await client.get(
                f"{base}/cycles/{latest['cycle']['cycle_id']}")).json()
            for payload in (latest, cycle):
                # A decoded unsupported zero stays evidence, yet it must not
                # become a phase sum, a difference or an apparent power.
                assert "inverter_reactive_phase_sum" not in payload["derived"]
                assert "inverter_reactive_difference" not in payload["derived"]
                assert "inverter_apparent_power_total_from_pq" not in payload["derived"]
            assert cycle["derived"]["inverter_active_phase_sum"] == \
                latest["derived"]["inverter_active_phase_sum"]
    asyncio.run(check())


class EvidenceTransport:
    def __init__(self):
        self.calls = []
    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        words = [0] * count
        if address == 0x0480:
            mask = (1 << 64) - 1
            for definition in CAT.definitions:
                if "_reactive_power_" in definition.id and 0 <= definition.address - address < 64:
                    mask &= ~(1 << (definition.address - address))
            words[:4] = [(mask >> shift) & 0xffff for shift in (48, 32, 16, 0)]
            words[5] = 0xfffe  # 0x0485 I16 total: -20 W; do not normalize.
            words[6] = 0       # 0x0486 measured Q=0, provisional semantics.
            words[15] = 0xfffd # 0x048F I16 inverter L1 P: -30 W.
        return words
    def disconnect(self):
        pass


def fixture(tmp_path):
    database = tmp_path / "synthetic.sqlite"
    store = Store(database)
    acquire_cycle(DEVICE, EvidenceTransport(), CAT, store)
    acquire_cycle(DEVICE, EvidenceTransport(), CAT, store)
    acquire_cycle(OTHER, EvidenceTransport(), CAT, store)
    store.close()
    settings = Settings(str(database), "", (DEVICE, OTHER))
    return settings, database


def test_version_endpoint_matches_package_and_frontend_assets_revalidate(tmp_path):
    import ari_sofar
    import tomllib
    settings, database = fixture(tmp_path)
    project_version = tomllib.loads(
        (ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert ari_sofar.__version__ == project_version

    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT, OTHER.id: CAT},
                                                    database, start_workers=False))) as client:
            payload = await (await client.get("/api/v1/version")).json()
            assert payload == {"version": ari_sofar.__version__, "api": "v1"}
            index = await client.get("/")
            html = await index.text()
            assert 'id="app-version"' in html
            assert "v0.3.8" not in html
            # Frontend assets must not be served from an older cached bundle.
            assert "no-store" in index.headers["Cache-Control"]
            script = await client.get("/static/js/app.js")
            assert "no-store" in script.headers["Cache-Control"]
    asyncio.run(check())


def test_persisted_api_history_sample_raw_and_isolation(tmp_path):
    settings, database = fixture(tmp_path)
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT, OTHER.id: CAT},
                                               database, start_workers=False))) as client:
            assert (await client.get("/api/v1/devices")).status == 200
            latest = await (await client.get(f"/api/v1/devices/{DEVICE.id}/latest")).json()
            signed = next(m for m in latest["measurements"] if m["name"] == "inverter_active_power_total")
            assert signed["value"] == -20
            assert signed["raw_words"] == [65534]
            assert signed["semantic_status"] == "provisional"
            assert next(m for m in latest["measurements"] if m["name"] == "inverter_reactive_power_total")["value"] == 0
            assert latest["derived"]["inverter_active_phase_sum"]["value"] != signed["value"]
            assert latest["ac_capability"]["available"] is True
            assert latest["ac_capability"]["raw_words"] != [0, 0, 0, 0]
            registers = {r["measurement_id"]: r
                         for r in latest["ac_capability"]["registers"]}
            assert registers["inverter_reactive_power_l1"]["supported"] is False
            # The mask word and the measurement's own word come from one block.
            assert registers["inverter_reactive_power_l1"]["raw_word"] == 0
            assert registers["inverter_active_power_l1"]["raw_word"] == 0xFFFD
            assert registers["inverter_active_power_l1"]["address"] == 0x048F
            assert "inverter_reactive_phase_sum" not in latest["derived"]
            assert "inverter_reactive_difference" not in latest["derived"]
            assert "inverter_apparent_power_total_from_pq" not in latest["derived"]
            energy = await (await client.get(f"/api/v1/devices/{DEVICE.id}/energy",
                params={"channel": "inverter_active_power_total",
                        "start": "2020-01-01T00:00:00Z",
                        "end": "2040-01-01T00:00:00Z"})).json()
            assert energy["status"] == "calculated" and energy["negative_kwh"] < 0
            assert energy["positive_kwh"] == 0
            missing = await (await client.get(f"/api/v1/devices/{DEVICE.id}/history",
                params={"channel": "battery1_power", "start": "2026-01-01T00:00:00+00:00",
                        "end": "2026-01-01T00:10:00+00:00"})).json()
            assert missing["samples"] == []
            now = datetime.now(timezone.utc)
            url = f"/api/v1/devices/{DEVICE.id}/history"
            params = {"channel": "inverter_active_power_total",
                      "start": (now - timedelta(minutes=1)).isoformat(),
                      "end": (now + timedelta(minutes=1)).isoformat(), "limit": 1}
            page = await (await client.get(url, params=params)).json()
            assert len(page["samples"]) == 1 and page["next_cursor"]
            params["cursor"] = page["next_cursor"]
            second = await (await client.get(url, params=params)).json()
            assert len(second["samples"]) == 1 and second["next_cursor"] is None
            assert second["samples"][0]["measurement_id"] != page["samples"][0]["measurement_id"]
            mid = signed["measurement_id"]
            exact = await (await client.get(f"/api/v1/devices/{DEVICE.id}/samples/{mid}")).json()
            assert exact["cycle_id"] == latest["cycle"]["cycle_id"]
            assert exact["request_started_at"] and exact["response_received_at"]
            assert (await client.get(f"/api/v1/devices/{OTHER.id}/samples/{mid}")).status == 404
            raw = await (await client.get(f"/api/v1/devices/{DEVICE.id}/raw")).json()
            assert raw["blocks"][0]["raw_words"][5] == 65534
            assert any(r["definition"] is None for r in raw["blocks"][0]["registers"])
            assert raw["blocks"][0]["registers"][5]["decoded_value"] == -20
            assert raw["blocks"][0]["registers"][5]["decoded_original_words"] == [65534]
            cycle = await (await client.get(
                f"/api/v1/devices/{DEVICE.id}/cycles/{latest['cycle']['cycle_id']}")).json()
            assert cycle["measurements"] and cycle["blocks"]
            bad = await client.get(url, params={**params, "limit": "1001"})
            assert bad.status == 400
            bad = await client.get(url, params={**params,
                "start": (now - timedelta(days=1)).isoformat()})
            assert bad.status == 400
            bad = await client.get(url, params={**params, "channel": "not_a_register"})
            assert bad.status == 400
            assert (await client.get("/static/../config.toml")).status == 404
            assert (await client.get("/api/v1/devices", headers={"Origin": "https://evil.invalid"})).status == 403
            assert (await client.get("/api/v1/devices", headers={"Host": "evil.invalid"})).status == 403
            assert (await client.post("/api/v1/devices")).status == 405
    asyncio.run(check())


def test_historical_raw_does_not_inherit_new_catalogue_mapping(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        db.execute("""UPDATE blocks SET catalogue_version='historical-version'
                      WHERE device_id=?""", (DEVICE.id,))
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            result = await (await client.get(f"/api/v1/devices/{DEVICE.id}/raw")).json()
            block = result["blocks"][0]
            assert not block["current_catalogue_mapping_matches_evidence"]
            original = block["registers"][5]
            assert original["word"] == 65534
            assert original["definition"] is None
            assert original["decoded_measurement_id"] == "inverter_active_power_total"
            assert original["decoded_value"] == -20
    asyncio.run(check())


def test_series_pages_newest_first_and_preserves_historical_definition_identity(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        db.execute("""UPDATE measurements SET catalogue_version='historical'
            WHERE device_id=? AND name='inverter_active_power_l1'""", (DEVICE.id,))
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            path = f"/api/v1/devices/{DEVICE.id}/history/series"
            params = {"channel": "inverter_active_power_total", "limit": 1,
                      "start": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                      "end": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}
            first = await (await client.get(path, params=params)).json()
            assert first["has_more"]
            second = await (await client.get(path, params={
                **params, "before": first["oldest_id"]})).json()
            assert len(second["samples"]) == 1 and not second["has_more"]
            assert first["samples"][0]["measurement_id"] > second["samples"][0]["measurement_id"]
            tail = await (await client.get(path, params={
                **params, "after": second["newest_id"]})).json()
            assert tail["samples"][0]["measurement_id"] == first["samples"][0]["measurement_id"]
            historical = await (await client.get(path, params={
                **params, "channel": "inverter_active_power_l1"})).json()
            assert historical["samples"][0]["definition_status"] == "historical_definition_unavailable"
            assert historical["samples"][0]["location"] is None
            calculated = await (await client.get(path, params={
                **params, "channel": "inverter_apparent_power_l1"})).json()
            assert calculated["samples"][0]["calculated"]
            assert len(calculated["samples"][0]["sources"]) == 2
            assert calculated["samples"][0]["derivation"]["unit"] == "VA"
            pf = await (await client.get(path, params={
                **params, "channel": "inverter_calculated_pf_l1"})).json()
            assert pf["samples"] == []
            pcc = await (await client.get(path, params={
                **params, "channel": "pcc_apparent_power_l1"})).json()
            # Accepted calculated channel; without state evidence at or before
            # the cycle no experimental PCC estimate is fabricated.
            assert pcc["samples"] == []
    asyncio.run(check())


def test_missing_phase_is_not_filled_and_reported_total_remains_independent(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        latest = db.execute("""SELECT cycle_id FROM cycles WHERE device_id=?
            ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (DEVICE.id,)).fetchone()[0]
        db.execute("""DELETE FROM measurements WHERE device_id=? AND cycle_id=?
            AND name='inverter_active_power_l2'""", (DEVICE.id, latest))
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            snapshot = await (await client.get(f"/api/v1/devices/{DEVICE.id}/latest")).json()
            names = {m["name"] for m in snapshot["measurements"]}
            assert "inverter_active_power_l2" not in names
            assert "inverter_active_power_total" in names
            assert "inverter_active_phase_sum" not in snapshot["derived"]
            query = {"start": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                     "end": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}
            path = f"/api/v1/devices/{DEVICE.id}/history/series"
            l2 = await (await client.get(path, params={
                **query, "channel": "inverter_active_power_l2"})).json()
            total = await (await client.get(path, params={
                **query, "channel": "inverter_active_power_total"})).json()
            assert len(l2["samples"]) == 1
            assert len(total["samples"]) == 2
    asyncio.run(check())


def test_series_cursor_orders_chronologically_not_by_row_id(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        rows = db.execute(
            """SELECT measurement_id,cycle_id,device_id,name,raw_address,
                      raw_words_json,value,unit,decoder_version,semantic_status,
                      catalogue_version,block_id,catalogue_id,request_started_at,
                      response_received_at,communication_latency_ms,sign_status,
                      validation_status
               FROM measurements WHERE device_id=? AND name=?
               ORDER BY measurement_id""",
            (DEVICE.id, "inverter_active_power_total")).fetchall()
        assert len(rows) == 2
        older = rows[0]
        newer = rows[1]
        t1 = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        t2 = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        t0 = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat()
        db.execute("UPDATE measurements SET response_received_at=? WHERE measurement_id=?",
                   (t1, older[0]))
        db.execute("UPDATE measurements SET response_received_at=? WHERE measurement_id=?",
                   (t2, newer[0]))
        # Insert an older observation with a newer row ID (out-of-order insert).
        db.execute(
            """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
               catalogue_id,catalogue_version,decoder_version,communication_outcome)
               VALUES(?,?,?,?,?,?,?,?)""",
            ("out-of-order-cycle", DEVICE.id, t0, t0,
             older[12], older[10], older[8], "success"))
        db.execute(
            """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
               raw_words_json,value,unit,decoder_version,semantic_status,
               catalogue_version,block_id,catalogue_id,request_started_at,
               response_received_at,communication_latency_ms,sign_status,
               validation_status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("out-of-order-cycle", DEVICE.id, older[3], older[4], older[5],
             -99.0, older[7], older[8], older[9], older[10], None, older[12],
             t0, t0, None, older[16], older[17]))
        inserted_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        assert inserted_id > max(older[0], newer[0])
    start = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    end = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    queries = EvidenceQueries(database)
    first = queries.series(DEVICE.id, "inverter_active_power_total",
                           start, end, 2)
    assert [item["measurement_id"] for item in first["samples"]] == [older[0], newer[0]]
    assert first["has_more"] is True
    assert first["oldest_id"] == older[0] and first["newest_id"] == newer[0]
    before = queries.series(DEVICE.id, "inverter_active_power_total",
                            start, end, 2, before=first["oldest_id"])
    assert [item["measurement_id"] for item in before["samples"]] == [inserted_id]
    tail = queries.series(DEVICE.id, "inverter_active_power_total",
                          start, end, 2, after=first["oldest_id"])
    assert [item["measurement_id"] for item in tail["samples"]] == [newer[0]]
    empty = queries.series(DEVICE.id, "inverter_active_power_total",
                           start, end, 2, after=first["newest_id"])
    assert empty["samples"] == []


def test_oversized_history_window_pages_without_silent_sample_loss(tmp_path):
    settings, database = fixture(tmp_path)
    store = Store(database)
    for _ in range(1200):
        acquire_cycle(DEVICE, EvidenceTransport(), CAT, store)
    store.close()
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            path = f"/api/v1/devices/{DEVICE.id}/history/series"
            params = {"channel": "inverter_active_power_total", "limit": 1200,
                      "start": (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(),
                      "end": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()}
            # 60-minute maximum is enforced; use an exact one-hour interval.
            params["start"] = (datetime.fromisoformat(params["end"]) -
                               timedelta(hours=1)).isoformat()
            first = await (await client.get(path, params=params)).json()
            assert len(first["samples"]) == 1200 and first["has_more"]
            with sqlite3.connect(database) as db:
                one = first["samples"][0]
                original = db.execute("""SELECT response_received_at FROM measurements
                    WHERE measurement_id=?""", (one["measurement_id"],)).fetchone()[0]
                assert one["response_received_at"] == original
            second = await (await client.get(path, params={
                **params, "before": first["oldest_id"]})).json()
            assert len(second["samples"]) == 2 and not second["has_more"]
            ids = [r["measurement_id"] for r in first["samples"] + second["samples"]]
            assert len(set(ids)) == 1202
            assert all(sample["value"] == -20 for sample in first["samples"] + second["samples"])
    asyncio.run(check())


def test_export_streams_original_words_and_signed_values(tmp_path):
    settings, database = fixture(tmp_path)
    now = datetime.now(timezone.utc)
    export_start = (now - timedelta(minutes=5)).isoformat()
    export_end = (now + timedelta(minutes=5)).isoformat()
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT, OTHER.id: CAT},
                                               database, start_workers=False))) as client:
            params = {"device": DEVICE.id, "start": export_start,
                      "end": export_end, "layer": "raw", "format": "jsonl"}
            response = await client.get("/api/v1/export", params=params)
            blocks = [json.loads(line) for line in (await response.text()).splitlines()]
            assert len(blocks) == 6 and blocks[0]["raw_words"][5] == 65534
            params.update(layer="decoded", format="csv")
            output = await (await client.get("/api/v1/export", params=params)).text()
            assert "inverter_active_power_total" in output and "-20.0" in output
            store = Store(database)
            try:
                decoded = io.StringIO()
                store.export_csv(DEVICE.id, decoded)
                assert output == decoded.getvalue()
                for layer, fmt, cli_method in (
                    ("raw", "csv", store.export_raw_csv),
                    ("raw", "jsonl", store.export_raw_jsonl),
                ):
                    params.update(layer=layer, format=fmt)
                    web_output = await (await client.get("/api/v1/export",
                                                           params=params)).text()
                    cli_output = io.StringIO()
                    cli_method(DEVICE.id, cli_output)
                    assert web_output == cli_output.getvalue()
                    assert "catalogue_compatibility_status" in web_output
                    assert "decode_error" in web_output or "decoding_error" in web_output
            finally:
                store.close()
    asyncio.run(check())


def test_web_export_keeps_malformed_received_words_and_failed_request_metadata(tmp_path):
    settings, database = fixture(tmp_path)
    class Malformed:
        def read_holding_registers(self, address, count):
            if address == 0x0480:
                return list(range(count + 2))
            if address == 0x0584:
                raise TimeoutError("synthetic transport timeout")
            return [0] * count
        def disconnect(self):
            pass
    store = Store(database)
    acquire_cycle(DEVICE, Malformed(), CAT, store)
    store.close()
    now = datetime.now(timezone.utc)
    export_start = (now - timedelta(minutes=5)).isoformat()
    export_end = (now + timedelta(minutes=5)).isoformat()
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            params = {"device": DEVICE.id, "start": export_start,
                      "end": export_end, "layer": "raw", "format": "jsonl"}
            exported = [json.loads(line) for line in (await (
                await client.get("/api/v1/export", params=params)).text()).splitlines()]
            ac = next(r for r in exported if r["block_name"] == "ac" and
                      r["communication_outcome"] == "communication_error")
            assert ac["register_count"] == 62 and len(ac["raw_words"]) == 64
            assert ac["raw_words"][-2:] == [62, 63]
            assert "Expected 62 words, received 64" in ac["communication_error"]
            pv = next(r for r in exported if r["block_name"] == "pv" and
                      r["communication_outcome"] == "communication_error")
            assert pv["raw_words"] is None
            assert "TimeoutError" in pv["communication_error"]
            params["format"] = "csv"
            csv_rows = list(csv.DictReader(io.StringIO(await (
                await client.get("/api/v1/export", params=params)).text())))
            assert any(r["register_address"] == str(0x0480 + 63) and
                       r["original_register_word"] == "63" for r in csv_rows)
            assert any(r["block_name"] == "pv" and r["original_register_word"] == "" and
                       r["communication_error"] for r in csv_rows)
    asyncio.run(check())


def test_ws_clients_are_observers_and_bounded(tmp_path):
    settings, database = fixture(tmp_path)
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            runtime = client.server.app[RUNTIME]
            async with client.ws_connect("/ws/v1/measurements") as first:
                async with client.ws_connect("/ws/v1/measurements") as second:
                    assert not runtime.workers and len(runtime.subscribers) == 2
                    for n in range(10):
                        runtime.publish(DEVICE.id, str(n))
                    assert all(queue.qsize() <= 2 for queue in runtime.subscribers)
                    assert (await first.receive_json())["device_id"] == DEVICE.id
                    assert (await second.receive_json())["device_id"] == DEVICE.id
                assert len(runtime.subscribers) == 1
            assert not runtime.workers and not runtime.subscribers
    asyncio.run(check())


def test_authenticated_local_api_rejects_missing_or_wrong_password(tmp_path):
    settings, database = fixture(tmp_path)
    async def check():
        app = create_app(settings, {DEVICE.id: CAT}, database, start_workers=False,
                         access_token="synthetic-secret")
        async with TestClient(TestServer(app)) as client:
            assert (await client.get("/api/v1/devices")).status == 401
            wrong = base64.b64encode(b"viewer:wrong").decode()
            assert (await client.get("/api/v1/devices",
                headers={"Authorization": f"Basic {wrong}"})).status == 401
            correct = base64.b64encode(b"viewer:synthetic-secret").decode()
            assert (await client.get("/api/v1/devices",
                headers={"Authorization": f"Basic {correct}"})).status == 200
    asyncio.run(check())


def test_local_owner_rejects_duplicate_services(tmp_path):
    assert not service_active(OTHER)
    owner = ServiceOwnership([OTHER])
    try:
        assert service_active(OTHER)
        found = owning_process(OTHER)
        assert found is not None and found["pid"] > 0
        with pytest.raises(ServiceOwnershipError):
            ServiceOwnership([OTHER])
    finally:
        owner.close()
    assert not service_active(OTHER)


def test_viewer_startup_defers_heavy_additive_index_build(tmp_path, monkeypatch):
    from ari_sofar import storage as storage_module
    additive = {name for name, _statement in
                storage_module._CONTROL_EVIDENCE_INDEXES}
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        for name in additive:
            db.execute(f"DROP INDEX IF EXISTS {name}")
        db.commit()
    started = threading.Event()
    release = threading.Event()
    original = storage_module.Store._create_additive_indexes

    def blocked(self, missing, **kwargs):
        started.set()
        assert release.wait(timeout=5.0)
        return original(self, missing, **kwargs)

    monkeypatch.setattr(storage_module.Store, "_create_additive_indexes",
                        blocked)

    async def check():
        app = create_app(settings, {DEVICE.id: CAT}, database,
                         start_workers=False, defer_additive_indexes=True)
        async with TestClient(TestServer(app)) as client:
            response = await asyncio.wait_for(
                client.get("/api/v1/version"), timeout=1.0)
            assert response.status == 200
            assert started.wait(timeout=1.0)
            with sqlite3.connect(database) as db:
                existing = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
            assert not (additive & existing)
            release.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with sqlite3.connect(database) as db:
                    existing = {row[0] for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'")}
                if additive <= existing:
                    break
                await asyncio.sleep(0.02)
            assert additive <= existing

    try:
        asyncio.run(check())
    finally:
        release.set()


def test_real_service_starts_one_worker_per_device_not_per_client(tmp_path):
    settings, database = fixture(tmp_path)
    counters = {DEVICE.id: [], OTHER.id: []}
    class Transport:
        def __init__(self, device):
            self.device = device
        def read_holding_registers(self, address, count):
            return [0] * count
        def disconnect(self):
            counters[self.device].append("closed")
    async def check():
        app = create_app(settings, {DEVICE.id: CAT, OTHER.id: CAT}, database,
                         cycles=2, transport_factory=lambda device: Transport(device.id))
        async with TestClient(TestServer(app)) as client:
            runtime = app[RUNTIME]
            assert len(runtime.workers) == 2
            async with client.ws_connect("/ws/v1/measurements"):
                async with client.ws_connect("/ws/v1/measurements"):
                    assert len(runtime.workers) == 2
                    await asyncio.gather(*runtime.workers.values())
            with sqlite3.connect(database) as db:
                counts = dict(db.execute("""SELECT device_id,count(*) FROM cycles
                   GROUP BY device_id"""))
                assert counts == {DEVICE.id: 4, OTHER.id: 3}
        assert counters == {DEVICE.id: ["closed"], OTHER.id: ["closed"]}
        assert not service_active(OTHER)
    asyncio.run(check())


def test_energy_excludes_known_failure_even_inside_gap_limit(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        rows = db.execute("""SELECT measurement_id,cycle_id FROM measurements
            WHERE device_id=? AND name='inverter_active_power_total'
            ORDER BY measurement_id""", (DEVICE.id,)).fetchall()
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for index, (mid, cycle_id) in enumerate(rows):
            at = (start + timedelta(seconds=index * 2)).isoformat()
            db.execute("UPDATE measurements SET response_received_at=? WHERE measurement_id=?", (at, mid))
        db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,catalogue_id,
            catalogue_version,decoder_version,communication_outcome)
            VALUES('synthetic-failure',?,?, 'cat','1','decoder','partial_failure')""",
            (DEVICE.id, (start + timedelta(seconds=1)).isoformat()))
        db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,
            request_started_at,outcome,error,raw_words_json)
            VALUES('synthetic-failure',?,'ac',1156,42,?,'communication_error','timeout',NULL)""",
            (DEVICE.id, (start + timedelta(seconds=1)).isoformat()))
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            payload = await (await client.get(f"/api/v1/devices/{DEVICE.id}/energy", params={
                "channel": "inverter_active_power_total",
                "start": "2025-12-31T23:59:59Z", "end": "2026-01-01T00:00:03Z"})).json()
            assert payload["status"] == "no_coverage"
            assert payload["coverage_seconds"] == 0
            assert payload["negative_kwh"] is None
            assert any(r[2].startswith("acquisition_failure") for r in payload["excluded_intervals"])
    asyncio.run(check())


def test_energy_channels_do_not_merge_phase_and_reported_total(tmp_path):
    settings, database = fixture(tmp_path)
    with sqlite3.connect(database) as db:
        rows = db.execute("""SELECT measurement_id,cycle_id FROM measurements
            WHERE device_id=? AND name IN ('inverter_active_power_total','inverter_active_power_l1')
            ORDER BY measurement_id""", (DEVICE.id,)).fetchall()
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for mid, cycle_id in rows:
            order = db.execute("SELECT started_at FROM cycles WHERE cycle_id=?", (cycle_id,)).fetchone()[0]
            at = start if order == db.execute("""SELECT min(started_at) FROM cycles
                WHERE device_id=?""", (DEVICE.id,)).fetchone()[0] else start + timedelta(seconds=1)
            db.execute("UPDATE measurements SET response_received_at=? WHERE measurement_id=?",
                       (at.isoformat(), mid))
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT}, database,
                                               start_workers=False))) as client:
            results = {}
            for name in ("inverter_active_power_total", "inverter_active_power_l1"):
                results[name] = await (await client.get(f"/api/v1/devices/{DEVICE.id}/energy",
                    params={"channel": name, "start": start.isoformat(),
                            "end": (start + timedelta(seconds=1)).isoformat()})).json()
            total, phase = results.values()
            assert total["status"] == phase["status"] == "calculated"
            assert total["coverage_fraction"] == phase["coverage_fraction"] == 1
            assert total["negative_kwh"] != phase["negative_kwh"]
            assert total["channel"] != phase["channel"]
    asyncio.run(check())


def test_v4_copy_migration_adds_only_indexes(tmp_path):
    settings, database = fixture(tmp_path)
    before = sqlite3.connect(database)
    source = tmp_path / "schema4.sqlite"
    before.execute("UPDATE schema_info SET version=4")
    before.execute("DROP INDEX measurements_history")
    before.execute("DROP INDEX measurements_cycle")
    before.execute("DROP TABLE auxiliary_values")
    before.execute("DROP TABLE auxiliary_blocks")
    before.execute("DROP TABLE auxiliary_snapshots")
    before.commit()
    with sqlite3.connect(source) as copy:
        before.backup(copy)
    before.close()
    original = sqlite3.connect(source)
    evidence = original.execute("SELECT cycle_id,device_id,name,raw_words_json,value FROM measurements").fetchall()
    original.close()
    migrated = Store(source)
    assert migrated.db.execute("SELECT version FROM schema_info").fetchone()[0] == 9
    assert migrated.db.execute("SELECT cycle_id,device_id,name,raw_words_json,value FROM measurements").fetchall() == evidence
    assert migrated.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    migrated.close()


def _internal_measurement(name, value, unit, raw, measurement_id=1,
                          cycle_id="c1",
                          observed_at="2026-01-01T00:00:01+00:00"):
    return {"measurement_id": measurement_id, "name": name, "value": value,
            "unit": unit, "raw_words": raw, "cycle_id": cycle_id,
            "request_started_at": "2026-01-01T00:00:00+00:00",
            "response_received_at": observed_at,
            "catalogue_id": "sofar_hyd_g3_v05", "catalogue_version": "0.5.0",
            "decoder_version": "ari-sofar-decoder/0.1.1",
            "semantic_status": "provisional", "validation_status": "provisional"}


def test_internal_status_distinguishes_state_bus_and_capability():
    now = datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc)
    state = _internal_measurement("inverter_operating_state", 2, "code", [2], 1)
    bus = _internal_measurement("dc_bus_voltage", 684.3, "V", [6843], 2)
    snapshot = {"cycle": {"cycle_id": "c1"}, "measurements": [state, bus]}
    mask = {"raw_words": [0, 504, 1, 65535],
            "response_received_at": "2026-01-01T00:00:00+00:00",
            "block_id": 9}
    result = internal_status(snapshot, mask, latest_state=state, latest_bus=bus,
                             now=now, bus_target_interval_s=5,
                             state_target_interval_s=1)
    assert result["state"]["status"] == "acquired_latest_cycle"
    assert result["state"]["interpretation"].startswith("grid-connected")
    assert result["state"]["measurement"]["raw_words"] == [2]
    assert result["dc_bus"]["status"] == "acquired_latest_cycle"
    assert result["dc_bus"]["capability"] == "supported"
    assert result["dc_bus"]["mask_words"] == [0, 504, 1, 65535]
    assert result["dc_bus"]["in_latest_cycle"] is True
    assert result["dc_bus"]["age_seconds"] == 1.0

    # Independent previous bus observation: state is in the latest cycle,
    # bus is not, but it is still fresh for its 5 s target.
    newer = {"cycle": {"cycle_id": "c2"}, "measurements": [state]}
    previous = internal_status(newer, mask, latest_state=state, latest_bus=bus,
                               now=now, bus_target_interval_s=5,
                               state_target_interval_s=1)
    assert previous["dc_bus"]["status"] == "fresh_previous_observation"
    assert previous["dc_bus"]["in_latest_cycle"] is False
    assert previous["dc_bus"]["latest_cycle_measurement"] is None
    assert previous["dc_bus"]["measurement"]["raw_words"] == [6843]

    stale = internal_status(newer, mask, latest_state=state, latest_bus=bus,
                            now=datetime(2026, 1, 1, 0, 2, 0,
                                         tzinfo=timezone.utc),
                            bus_target_interval_s=5, state_target_interval_s=1)
    assert stale["dc_bus"]["status"] == "stale_observation"
    assert stale["dc_bus"]["freshness"] == "stale"

    failed = internal_status(
        newer, mask, latest_state=state, latest_bus=bus,
        bus_block={"outcome": "communication_error", "error": "timeout",
                   "request_started_at": "2026-01-01T00:00:03+00:00",
                   "response_received_at": None, "block_id": 11},
        now=datetime(2026, 1, 1, 0, 0, 4, tzinfo=timezone.utc),
        bus_target_interval_s=5, state_target_interval_s=1)
    assert failed["dc_bus"]["status"] == "communication_failure"
    assert failed["dc_bus"]["measurement"]["raw_words"] == [6843]

    clear = internal_status({"cycle": {"cycle_id": "c1"}, "measurements": [state]},
                            {"raw_words": [0, 0, 0, 0x0FFF],
                             "response_received_at": "t", "block_id": 10},
                            latest_state=state, now=now)
    assert clear["dc_bus"]["status"] == "unsupported"

    unknown = internal_status({"cycle": {"cycle_id": "c1"}, "measurements": []},
                              None, now=now)
    assert unknown["dc_bus"]["status"] == "never_acquired"
    assert unknown["dc_bus"]["capability"] == "not_acquired"
    assert unknown["state"]["status"] == "never_acquired"


def test_shared_snapshot_history_routes_distinguish_unavailable_and_communication(
        tmp_path, monkeypatch):
    from ari_sofar.devices import CommunicationInterface, Device
    from ari_sofar.local_acquisition.client import SnapshotClientError
    from ari_sofar.web import routes

    token = tmp_path / "snapshot.token"
    token.write_text("synthetic-token")
    token.chmod(0o600)
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=1, token_file=str(token), use_tls=False,
        enabled=True, catalogue="sofar_hyd_g3_v06",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=1, token_file=str(token), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    settings = Settings(database=str(database), catalogue_path="",
                        devices=(device,), retention_hours=6)
    query = {
        "channel": "energy_counter_candidate_0684",
        "start": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        "end": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        "limit": 10,
    }

    async def unavailable(*_args, **_kwargs):
        raise SnapshotClientError(
            "unknown channel: energy_counter_candidate_0684",
            category="history_channel_not_recorded")

    async def invalid_request(*_args, **_kwargs):
        raise SnapshotClientError("invalid after cursor",
                                  category="invalid_history_query")

    async def communication_error(*_args, **_kwargs):
        raise SnapshotClientError("snapshot request failed: synthetic offline",
                                  category="snapshot_unavailable")

    async def check():
        app = create_app(settings, {device.id: CAT}, str(database), start_workers=False)
        async with TestClient(TestServer(app)) as client:
            monkeypatch.setattr(routes, "_fetch_local_history", unavailable)
            for endpoint in ("history/series", "history"):
                response = await client.get(
                    f"/api/v1/devices/{device.id}/{endpoint}", params=query)
                assert response.status == 200
                payload = await response.json()
                assert payload["samples"] == []
                assert payload["history_unavailable"]["category"] == \
                    "channel_not_recorded"
                assert "not recorded by the shared local-acquisition history" in \
                    payload["history_unavailable"]["message"]
            monkeypatch.setattr(routes, "_fetch_local_history", invalid_request)
            for endpoint in ("history/series", "history"):
                response = await client.get(
                    f"/api/v1/devices/{device.id}/{endpoint}", params=query)
                assert response.status == 400
                payload = await response.json()
                assert payload["error_category"] == "invalid_history_request"
                assert "invalid after cursor" in payload["error"]
                assert "history_unavailable" not in payload
            monkeypatch.setattr(routes, "_fetch_local_history", communication_error)
            for endpoint in ("history/series", "history"):
                response = await client.get(
                    f"/api/v1/devices/{device.id}/{endpoint}", params=query)
                assert response.status == 503
                payload = await response.json()
                assert payload["error_category"] == "snapshot_unavailable"
                assert "synthetic offline" in payload["error"]

    asyncio.run(check())
