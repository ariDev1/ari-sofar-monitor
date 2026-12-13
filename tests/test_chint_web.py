import asyncio
from dataclasses import replace

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.chint.read import MeterReadQueries
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME


def _app(chint_demo):
    catalogue = load_catalogue(chint_demo.root / "registers/sofar_hyd_g3.toml")
    settings = replace(chint_demo.settings,
                       database=str(chint_demo.inverter_db))
    return create_app(
        settings, {d.id: catalogue for d in settings.devices},
        settings.database, start_workers=False,
        meters=chint_demo.registry.meters,
        meter_catalogues={m.meter_id: chint_demo.catalogue
                          for m in chint_demo.registry.meters},
        meter_queries=MeterReadQueries(chint_demo.meter_db))


def test_meter_registry_latest_history_and_raw_evidence(chint_demo):
    async def scenario():
        client = TestClient(TestServer(_app(chint_demo)))
        await client.start_server()
        try:
            listing = await (await client.get("/api/v1/meters")).json()
            assert listing["configured"] is True
            assert listing["passive_receive_only"] is True
            assert len(listing["meters"]) == 2
            home = next(m for m in listing["meters"]
                        if m["meter_id"] == "chint_home_synthetic")
            assert home["installation_id"] == "inverter_home"
            assert home["data"]["synthetic"] is True
            assert home["transmit_capability"] == "absent"
            assert home["serial"] is None

            latest = await (await client.get(
                "/api/v1/meters/chint_home_synthetic/latest")).json()
            assert latest["synthetic"] is True
            assert latest["source_labels"] == ["synthetic_fixture"]
            assert latest["observations"]
            assert all(o["raw_words"] for o in latest["observations"])
            assert any(o["value_primary"] is not None for o in latest["observations"])
            assert all(o["eligibility"] == "not_calculation_eligible"
                       for o in latest["observations"])
            assert latest["calculated"]["rms_apparent_power"]
            assert all(item["labelled_apparent_power"] is False
                       for item in latest["calculated"]["pq_vector_diagnostic"])

            history = await (await client.get(
                "/api/v1/meters/chint_home_synthetic/history",
                params={"channel": "grid_active_power_total",
                        "start": "2026-12-13T05:59:00+00:00",
                        "end": "2026-12-13T06:01:00+00:00"})).json()
            assert history["samples"] and history["synthetic"] is True

            invalid = await client.get(
                "/api/v1/meters/chint_home_synthetic/history",
                params={"channel": "not_a_register"})
            assert invalid.status == 400

            frames = await (await client.get(
                "/api/v1/meters/chint_home_synthetic/frames")).json()
            assert any(f["parse_status"] == "crc_error" for f in frames["frames"])
            assert all(f["raw_hex"] for f in frames["frames"])
            assert all(f["session_source_label"] == "synthetic_fixture"
                       for f in frames["frames"])
            exchanges = await (await client.get(
                "/api/v1/meters/chint_home_synthetic/exchanges")).json()
            outcomes = {e["outcome"] for e in exchanges["exchanges"]}
            assert {"success", "exception", "timeout", "response_crc_error",
                    "partial_response"} <= outcomes
            assert any(e["duplicate"] for e in exchanges["exchanges"])

            comparison = await (await client.get(
                "/api/v1/meters/comparison",
                params={"meter_id": "chint_home_synthetic",
                        "start": "2026-12-13T05:59:00+00:00",
                        "end": "2026-12-13T06:01:00+00:00"})).json()
            assert comparison["simultaneity"] == "not_assumed"
            assert comparison["synthetic"] is True
            assert comparison["source_labels"] == ["synthetic_fixture"]
            assert comparison["comparisons"]
            assert all("primary" not in pair
                       for row in comparison["comparisons"]
                       for pair in row["sample_pairs"])
            assert comparison["energy"]["difference"]["qualified"] is False

            missing = await client.get("/api/v1/meters/nope/latest")
            assert missing.status == 404
            post = await client.post("/api/v1/meters")
            assert post.status == 405
        finally:
            await client.close()

    asyncio.run(scenario())


def test_meter_database_absence_is_not_a_zero_measurement(chint_demo, tmp_path):
    async def scenario():
        app = _app(chint_demo)
        app[RUNTIME].meter_queries = MeterReadQueries(tmp_path / "absent.sqlite")
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            latest = await client.get(
                "/api/v1/meters/chint_home_synthetic/latest")
            assert latest.status == 404
            listing = await (await client.get("/api/v1/meters")).json()
            assert listing["meters"][0]["data"]["observations"] == 0
            assert listing["meters"][0]["data"]["latest_observation_at"] is None
        finally:
            await client.close()

    asyncio.run(scenario())
