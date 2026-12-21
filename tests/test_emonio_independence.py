"""SOFAR Monitor must remain independent of any Emonio Viewer/device."""
from __future__ import annotations

import asyncio
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.ems.config import load_ems_config
from ari_sofar.web.keys import RUNTIME
from test_interactive_control import _service

ROOT = Path(__file__).parents[1]


def test_live_emonio_runtime_files_config_and_routes_are_removed(tmp_path):
    assert not (ROOT / "src/ari_sofar/emonio_live.py").exists()
    assert not (ROOT / "src/ari_sofar/ems/emonio.py").exists()
    assert not (ROOT / "src/ari_sofar/web/frontend/js/emonio-view.js").exists()
    example = (ROOT / "config.ems.example.toml").read_text()
    assert "[ems.emonio]" not in example
    assert "127.0.0.1:8787" not in example
    assert "require_independent_emonio" not in example
    index = (ROOT / "src/ari_sofar/web/frontend/index.html").read_text()
    assert "Independent Emonio P3" not in index
    assert "emonio-strip" not in index
    assert "emonio-drawer" not in index
    loaded = load_ems_config(ROOT / "config.ems.example.toml")
    assert not hasattr(loaded, "emonio")
    assert not hasattr(loaded.regulation, "require_independent_emonio")

    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    assert not hasattr(runtime, "emonio_live_history")
    assert not hasattr(runtime, "emonio_sample_task")
    assert not hasattr(runtime.ems_config, "emonio")

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            for path in ("/api/v1/emonio/live", "/api/v1/emonio/history"):
                response = await client.get(path)
                assert response.status == 404, path
            status = await (await client.get("/api/v1/ems/status")).json()
            assert "emonio" not in status
            advisory = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
            assert advisory["contract"] == "ems_supervised_regulation_inspection_v1"
            assert "last_emonio_status" not in advisory
            assert "independent_emonio" not in advisory["last_evaluation"]
            assert advisory["last_evaluation"]["status"] == "disabled"
            # Existing generic CHINT passive-meter interface is preserved.
            meters = await client.get("/api/v1/meters")
            assert meters.status == 200
            meter_payload = await meters.json()
            assert "meters" in meter_payload or "configured" in meter_payload
        finally:
            await client.close()

    asyncio.run(run())
