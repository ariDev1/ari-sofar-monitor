import asyncio
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.routes import _metadata
from ari_sofar.web.ownership import ServiceOwnership, ServiceOwnershipError, service_active
from ari_sofar.web.keys import RUNTIME

ROOT = Path(__file__).parents[1]
CAT = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
OTHER = replace(DEVICE, id="independent", address="192.0.2.19", logger_serial=987654)


def test_configured_battery_capacity_is_device_specific():
    home = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    assert _metadata(home)["battery_capacity_kwh"] == 10.24
    assert _metadata(DEVICE)["battery_capacity_kwh"] is None


class EvidenceTransport:
    def __init__(self):
        self.calls = []
    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        words = [0] * count
        if address == 0x0484:
            words[1] = 0xfffe  # I16 total: -20 W; do not normalize.
            words[2] = 0       # Measured Q=0, provisional semantics.
            words[11] = 0xfffd # I16 inverter L1 P: -30 W.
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
            assert raw["blocks"][0]["raw_words"][1] == 65534
            assert any(r["definition"] is None for r in raw["blocks"][0]["registers"])
            assert raw["blocks"][0]["registers"][1]["decoded_value"] == -20
            assert raw["blocks"][0]["registers"][1]["decoded_original_words"] == [65534]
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
            original = block["registers"][1]
            assert original["word"] == 65534
            assert original["definition"] is None
            assert original["decoded_measurement_id"] == "inverter_active_power_total"
            assert original["decoded_value"] == -20
    asyncio.run(check())


def test_export_streams_original_words_and_signed_values(tmp_path):
    settings, database = fixture(tmp_path)
    async def check():
        async with TestClient(TestServer(create_app(settings, {DEVICE.id: CAT, OTHER.id: CAT},
                                               database, start_workers=False))) as client:
            params = {"device": DEVICE.id, "start": "2020-01-01T00:00:00Z",
                      "end": "2040-01-01T00:00:00Z", "layer": "raw", "format": "jsonl"}
            response = await client.get("/api/v1/export", params=params)
            blocks = [json.loads(line) for line in (await response.text()).splitlines()]
            assert len(blocks) == 6 and blocks[0]["raw_words"][1] == 65534
            params.update(layer="decoded", format="csv")
            output = await (await client.get("/api/v1/export", params=params)).text()
            assert "inverter_active_power_total" in output and "-20.0" in output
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
        with pytest.raises(ServiceOwnershipError):
            ServiceOwnership([OTHER])
    finally:
        owner.close()
    assert not service_active(OTHER)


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
            assert payload["status"] == "calculated"
            assert payload["coverage_seconds"] == 0
            assert payload["negative_kwh"] == 0
            assert payload["excluded_intervals"][0][2].startswith("acquisition_failure")
    asyncio.run(check())


def test_v4_copy_migration_adds_only_indexes(tmp_path):
    settings, database = fixture(tmp_path)
    before = sqlite3.connect(database)
    source = tmp_path / "schema4.sqlite"
    before.execute("UPDATE schema_info SET version=4")
    before.execute("DROP INDEX measurements_history")
    before.execute("DROP INDEX measurements_cycle")
    before.commit()
    with sqlite3.connect(source) as copy:
        before.backup(copy)
    before.close()
    original = sqlite3.connect(source)
    evidence = original.execute("SELECT cycle_id,device_id,name,raw_words_json,value FROM measurements").fetchall()
    original.close()
    migrated = Store(source)
    assert migrated.db.execute("SELECT version FROM schema_info").fetchone()[0] == 5
    assert migrated.db.execute("SELECT cycle_id,device_id,name,raw_words_json,value FROM measurements").fetchall() == evidence
    assert migrated.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    migrated.close()
