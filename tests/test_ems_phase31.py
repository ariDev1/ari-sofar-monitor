"""Phase 3.1 EMS workspace performance and compact-payload regressions."""
from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings
from ari_sofar.ems.replay import run_replay
from ari_sofar.ems.reporting import compact_history_points
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.web.application import create_app

from test_ems_runtime import (BASE_TIME, build_production_db, make_config,
                              synthetic_device)

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")


def _replay_service(tmp_path, *, name="phase31", pcc_total=None):
    production = tmp_path / f"{name}-production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    values = {0: {"pcc_total": pcc_total}} if pcc_total is not None else None
    build_production_db(production, [home, lab], offsets=(0, 1, 3, 4),
                        start=BASE_TIME, values_by_index=values)
    config = make_config(tmp_path, [home, lab], database_name=f"{name}-ems.sqlite")
    start = BASE_TIME.isoformat()
    end = (BASE_TIME + timedelta(seconds=120)).isoformat()
    run_replay(production, config.database, config, [home, lab],
               start=start, end=end)
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"), (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)
    return home, lab, config, app, start, end


def test_compact_history_incremental_and_latest_contracts(tmp_path):
    home, _lab, _config, app, start, end = _replay_service(tmp_path)

    import asyncio

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            full = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 100})).json()
            assert full["point_count"] == 4
            assert "payload_contract" not in full
            full_decision = full["points"][0]["decisions"][0]
            assert "diagnostic" in full_decision and "simulation" in full_decision

            compact = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 100,
                        "compact": 1})).json()
            assert compact["payload_contract"] == "ems_history_compact_v1"
            assert compact["point_count"] == 4
            assert compact["last_frame_id"] is not None
            assert compact["incremental_after_frame_id"] is None
            assert compact["limit_reached"] is False
            decision = compact["points"][0]["decisions"][0]
            assert set(decision) == {
                "strategy_id", "validity_status", "constraint_status",
                "constraint_feasibility", "proposed", "adjusted",
                "effective_target"}
            assert decision["proposed"]["gdes_w"] is not None
            # Exact normalized metric values match the full contract.
            for name in ("pcc_total_w", "battery_power_w", "phase_cancellation"):
                assert compact["points"][0]["metrics"][name] == \
                    full["points"][0]["metrics"][name]

            incremental = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 100, "compact": 1,
                        "after_frame_id": compact["last_frame_id"]})).json()
            assert incremental["point_count"] == 0
            assert incremental["points"] == []

            limited = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 2,
                        "compact": 1})).json()
            assert limited["point_count"] == 2
            assert limited["limit_reached"] is True
            assert limited["last_frame_id"] == limited["points"][-1]["frame_id"]

            latest_full = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/latest")).json()
            latest_compact = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/latest",
                params={"compact": 1})).json()
            full_zero = next(item for item in latest_full["decisions"]
                             if item["strategy_id"] == "zero_pcc")
            compact_zero = next(item for item in latest_compact["decisions"]
                                if item["strategy_id"] == "zero_pcc")
            assert "input_measurements" in full_zero and "diagnostic" in full_zero
            assert "input_measurements" not in compact_zero
            assert "diagnostic" not in compact_zero
            assert compact_zero["proposed"] == full_zero["proposed"]
            assert compact_zero["simulation"]["status"] == \
                full_zero["simulation"]["status"]
            assert latest_compact["metrics"] == latest_full["metrics"]
            assert len(json.dumps(latest_compact)) < len(json.dumps(latest_full))
            # Read-only endpoints remain GET-only and reject invalid increment ids.
            assert (await client.post(
                f"/api/v1/ems/devices/{home.id}/history")).status == 405
            assert (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "compact": 1,
                        "after_frame_id": "-1"})).status == 400
        finally:
            await client.close()

    asyncio.run(scenario())


def test_cached_history_metrics_are_scoped_per_database_and_exact(tmp_path):
    home_a, _lab_a, config_a, _app_a, start, end = _replay_service(
        tmp_path, name="cached-a", pcc_total=111)
    home_b, _lab_b, config_b, _app_b, _start, _end = _replay_service(
        tmp_path, name="cached-b", pcc_total=999)
    store_a = EmsResearchStore(config_a.database, readonly=True)
    store_b = EmsResearchStore(config_b.database, readonly=True)
    try:
        first = compact_history_points(store_a, home_a.id, start=start,
                                       end=end, limit=100)
        second = compact_history_points(store_a, home_a.id, start=start,
                                        end=end, limit=100)
        other = compact_history_points(store_b, home_b.id, start=start,
                                       end=end, limit=100)
        assert first == second
        assert first["point_count"] == 4
        assert first["points"][0]["metrics"]["pcc_total_w"] != \
            other["points"][0]["metrics"]["pcc_total_w"]
    finally:
        store_a.close()
        store_b.close()


def test_ems_strategy_selector_validates_filters_and_reports_selection(tmp_path):
    home, _lab, _config, app, start, end = _replay_service(tmp_path)

    import asyncio

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            full = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 100,
                        "strategy": "zero_pcc"})).json()
            assert full["selected_strategy"] == "zero_pcc"
            assert "zero_pcc" in full["available_strategies"]
            assert full["point_count"] == 4
            assert all(
                decision["strategy_id"] == "zero_pcc"
                for point in full["points"] for decision in point["decisions"])
            assert all(point["decisions"] for point in full["points"])

            compact = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 100,
                        "compact": 1, "strategy": "phase_aware_research"})).json()
            assert compact["selected_strategy"] == "phase_aware_research"
            assert all(
                decision["strategy_id"] == "phase_aware_research"
                for point in compact["points"] for decision in point["decisions"])

            latest = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/latest",
                params={"strategy": "zero_pcc"})).json()
            assert latest["selected_strategy"] == "zero_pcc"
            assert latest["active_strategies"] == ["zero_pcc"]
            assert {item["strategy_id"] for item in latest["decisions"]} == {
                "zero_pcc"}

            unknown_history = await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "strategy": "does_not_exist"})
            assert unknown_history.status == 400
            assert "Unknown EMS strategy" in await unknown_history.text()
            unknown_latest = await client.get(
                f"/api/v1/ems/devices/{home.id}/latest",
                params={"strategy": "does_not_exist"})
            assert unknown_latest.status == 400
        finally:
            await client.close()

    asyncio.run(scenario())


def test_compact_history_queries_use_research_indexes(tmp_path):
    home, _lab, config, _app, _start, _end = _replay_service(tmp_path)
    store = EmsResearchStore(config.database, readonly=True)
    try:
        plan = [row[3] for row in store.db.execute(
            """EXPLAIN QUERY PLAN
               SELECT frame_id,session_id,device_id,cycle_id,source,
                      cycle_started_at,cycle_completed_at,reference_time,
                      generated_at,validation_status,computational_ms
               FROM ems_frames
               WHERE device_id=? AND reference_time>=? AND reference_time<=?
               ORDER BY reference_time, frame_id LIMIT ?""",
            (home.id, "2025-01-01", "2027-01-01", 1000))]
        assert any("ems_frames_device_time" in line for line in plan), plan
        frame_id = store.db.execute(
            "SELECT frame_id FROM ems_frames LIMIT 1").fetchone()[0]
        plan = [row[3] for row in store.db.execute(
            """EXPLAIN QUERY PLAN
               SELECT frame_id,strategy_id,validity_status,constraint_status,
                      constraint_feasibility,proposed_json,adjusted_json,
                      effective_target_json
               FROM ems_decisions
               WHERE frame_id IN (?) AND strategy_id IN (?,?,?,?,?)
               ORDER BY frame_id, strategy_id, decision_id""",
            (frame_id, "observe_autonomous", "zero_pcc", "charge_only",
             "fixed_battery_power", "phase_aware_research"))]
        assert any("ems_decisions_frame_strategy" in line for line in plan), plan
        latest_plan = [row[3] for row in store.db.execute(
            """EXPLAIN QUERY PLAN
               SELECT max(decision_id) FROM ems_decisions
               WHERE device_id=? AND strategy_id IN (?,?,?,?,?)
               GROUP BY strategy_id ORDER BY strategy_id""",
            (home.id, "observe_autonomous", "zero_pcc", "charge_only",
             "fixed_battery_power", "phase_aware_research"))]
        assert any("ems_decisions_device_time" in line for line in latest_plan), \
            latest_plan
    finally:
        store.close()
