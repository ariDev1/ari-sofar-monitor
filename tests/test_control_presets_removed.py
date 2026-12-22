"""Regression tests for removal of the experimental charging presets.

Manual Inverter Control, historical audit/System Log readability and general
EMS research recording remain intact; no preset module, state field, local
record dependency or HTTP route is exposed.
"""
from __future__ import annotations

import asyncio
import importlib

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.activity import _control_event
from ari_sofar.control.system_log import _map_activity_event
from test_interactive_control import _service


def test_preset_modules_routes_and_state_fields_removed(tmp_path):
    for module in ("ari_sofar.control.presets",
                   "ari_sofar.control.research_record"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module)

    app, home, _lab, _production = _service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state_response = await client.get(
                f"/api/v1/ems/devices/{home.id}/control")
            assert state_response.status == 200
            state = await state_response.json()
            manual = state["manual_research"]
            assert "presets" not in manual
            assert "preset_execution" not in manual
            assert "session" not in manual or "preset_execution" not in (
                manual.get("session") or {})
            # Manual control contracts remain present.
            for key in ("mode_control", "schedule_control",
                        "restoration", "control_capabilities",
                        "command_permission"):
                assert key in manual
            assert "ac_power_regulation" in state
            assert manual["schedule_control"]["fields"] == [
                "gdes_w", "blo_w", "bup_w"]
            for method, suffix in (
                    ("GET", "/control/presets"),
                    ("GET", "/control/presets/records"),
                    ("GET", "/control/presets/records/example"),
                    ("POST", "/control/presets/activate_100w_charging/activate"),
                    ("POST", "/control/presets/historical_100w_charging/cancel")):
                url = f"/api/v1/ems/devices/{home.id}{suffix}"
                response = await client.request(method, url, json={})
                assert response.status in (404, 405), (method, url, response.status)
        finally:
            await client.close()

    asyncio.run(run())


def test_historical_preset_audit_event_mapping_remains_readable():
    event = _control_event({
        "event_id": 99,
        "created_at": "2026-12-22T15:30:00+00:00",
        "event_type": "interactive_control_preset_completed",
        "payload": {
            "preset_id": "activate_100w_charging",
            "status": "verified",
            "outcome": "succeeded",
            "summary": "Charging preset succeeded: Activate 100 W charging",
            "display_label": "Charging preset succeeded",
            "success_criteria": {
                "charging_activation_successful": True,
                "battery_charging_stabilized_near_100w": True,
                "grid_power_optimization_achieved": None,
            },
            "physical_transmission": False,
        },
        "device_id": "inverter_home",
        "device_name": "ARI",
    }, {"session_id": "s1", "device_id": "inverter_home"}, "ARI")
    assert event["category"] == "apply"
    assert event["result"] == "verified"
    mapped = _map_activity_event(event)
    assert mapped["event_type"] == "control_preset_completed"
    assert mapped["severity"] == "SUCCESS"
    assert mapped["verification_status"] == "preset_verified"
    assert "Charging preset succeeded" in mapped["message"]
