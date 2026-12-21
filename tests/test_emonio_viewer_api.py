"""Read-only Emonio Viewer live API source, config and inspection endpoints."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.emonio_live import (EmonioViewerApiSource, validate_device_id,
                                    validate_viewer_url)
from ari_sofar.ems.config import (EmsConfig, EmsEmonioConfig, EmsLimits,
                                  default_disabled_config, load_ems_config)
from ari_sofar.ems.regulation import SupervisedRegulationConfig
from ari_sofar.web.keys import RUNTIME


class _ViewerServer:
    def __init__(self, *, timestamp: datetime, quality: str = "VALID"):
        self.timestamp = timestamp
        self.quality = quality
        self.requests: list[tuple[str, str]] = []
        self.payloads: dict[str, object] = {}
        self.update_defaults()

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _send(self, status: int, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append(("GET", self.path))
                if self.path in outer.payloads:
                    self._send(200, outer.payloads[self.path])
                else:
                    self._send(404, {"error": "not_found"})

            def do_POST(self):
                outer.requests.append(("POST", self.path))
                self._send(405, {"error": "method_not_allowed"})

            do_PUT = do_POST
            do_DELETE = do_POST

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def update_defaults(self):
        stamp = self.timestamp.isoformat()
        self.payloads = {
            "/api/v1/devices": [{
                "device_id": "emonio-test", "state": "ONLINE",
                "acquisition_state": "RUNNING", "sample_age_s": 0.21,
                "transport": "MODBUS_TCP", "quality": self.quality,
            }, {
                "device_id": "emonio-other", "state": "ONLINE",
                "acquisition_state": "RUNNING", "sample_age_s": 0.3,
                "transport": "MODBUS_TCP", "quality": "VALID",
            }],
            "/api/v1/devices/emonio-test": {
                "device_id": "emonio-test", "device_name": "Emonio test",
                "firmware_version": "3.0.80-release", "transport": "MODBUS_TCP",
                "state": "ONLINE", "acquisition_state": "RUNNING",
                "sample_age_s": 0.21, "quality": self.quality,
                "warnings": [],
                "sample": {
                    "cycle_id": "4242",
                    "cycle_started_utc": (
                        self.timestamp - timedelta(milliseconds=150)).isoformat(),
                    "cycle_finished_utc": stamp,
                    "cycle_span_ms": 150.0,
                    "schedule_lag_ms": 12.5,
                    "phase_a": {
                        "vrms": 223.5, "irms": 8.7, "p": -10.5,
                        "q": -1940.0, "s": 1940.0, "pf": -0.0054,
                        "frequency": 50.0, "energy": 10.1,
                    },
                    "phase_b": {
                        "vrms": 222.2, "irms": 9.0, "p": -49.0,
                        "q": -1980.0, "s": 1981.0, "pf": -0.0247,
                        "frequency": 50.0, "energy": 10.2,
                    },
                    "phase_c": {
                        "vrms": 225.5, "irms": 10.2, "p": 162.0,
                        "q": -2300.0, "s": 2310.0, "pf": 0.0701,
                        "frequency": 50.0, "energy": 10.3,
                    },
                    "total": {
                        "vrms": 223.7, "irms": 27.9, "p": 102.5,
                        "q": -6220.0, "s": 6231.0, "pf": 0.0164,
                        "frequency": 50.0, "energy": 30.6,
                    },
                    "derived": {
                        "sum_p": 102.5, "sum_q": -6220.0, "sum_s": 6231.0,
                        "delta_p": 0.0, "delta_q": 0.0, "delta_s": 0.0,
                    },
                },
            },
            "/api/v1/diagnostics/emonio-test": {
                "device_id": "emonio-test", "register_map_id":
                    "P3-3.0.79-verified",
                "event_deliveries_dropped": 0, "last_failure": None,
            },
        }

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


BASE = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def viewer_server():
    server = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.3))
    try:
        yield server
    finally:
        server.close()


def test_live_viewer_api_source_preserves_freshness_phase_alignment_and_provenance(
        viewer_server):
    source = EmonioViewerApiSource(
        viewer_url=viewer_server.url, device_id="emonio-test",
        max_age_s=10)
    reference = (viewer_server.timestamp + timedelta(milliseconds=500)).isoformat()
    result = source.read(now=reference)
    metadata = result["metadata"]
    assert result["status"]["status"] == "available"
    assert metadata["status"] == "available"
    assert metadata["source"] == "emonio_viewer_live_api"
    assert metadata["source_type"] == "viewer_api"
    assert metadata["read_only_http_get_only"] is True
    assert metadata["competing_transport_created"] is False
    assert metadata["fresh"] is True
    assert metadata["age_s"] == pytest.approx(0.5)
    assert metadata["max_age_s"] == 10.0
    assert metadata["record_timestamp"] == viewer_server.timestamp.isoformat()
    assert metadata["cycle_id"] == "4242"
    assert metadata["cycle_finished_at"] == viewer_server.timestamp.isoformat()
    assert metadata["data_quality"] == "VALID"
    assert metadata["viewer_state"] == "ONLINE"
    assert metadata["acquisition_state"] == "RUNNING"
    assert metadata["transport"] == "MODBUS_TCP"
    assert metadata["firmware_version"] == "3.0.80-release"
    assert metadata["measurement_location"]
    assert metadata["phase_mapping"] == {"A": "L1", "B": "L2", "C": "L3"}
    assert metadata["phase_alignment"][0] == {
        "viewer_phase": "A", "viewer_block": "phase_a", "mapped_phase": "L1"}
    assert metadata["phase_alignment"][3]["mapped_phase"] == "TOTAL"
    assert metadata["synchronization_uncertainty_s"] == 0.75
    assert metadata["diagnostics"]["register_map_id"] == "P3-3.0.79-verified"
    assert metadata["viewer_derived"]["sum_p_w"] == pytest.approx(102.5)
    assert metadata["provenance"]["source_type"] == (
        "existing_emonio_viewer_local_http_api")
    channels = result["channels"]
    assert channels["emonio_l1_active_power_w"]["value"] == -10.5
    assert channels["emonio_l2_reactive_power_var"]["value"] == -1980.0
    assert channels["emonio_l3_voltage_v"]["value"] == 225.5
    assert channels["emonio_total_active_power_w"]["value"] == 102.5
    assert channels["emonio_total_energy_kwh"]["value"] == 30.6
    assert channels["emonio_frequency_hz"]["value"] == 50.0
    assert channels["emonio_l1_active_power_w"]["quality"] == "valid"
    provenance = channels["emonio_l2_active_power_w"]["provenance"]
    assert provenance["viewer_phase"] == "B"
    assert provenance["mapped_phase"] == "L2"
    assert provenance["source_block"] == "phase_b"
    assert provenance["source_field"] == "p"
    assert provenance["cycle_id"] == "4242"
    assert provenance["phase_mapping"] == {"A": "L1", "B": "L2", "C": "L3"}
    # Only read-only GET requests were issued; no recording/control writes.
    assert viewer_server.requests
    assert {method for method, _ in viewer_server.requests} == {"GET"}
    assert all(path.startswith("/api/v1/") for _, path in viewer_server.requests)
    # Stale sample remains explicit with stale channel quality, not fresh.
    stale = source.read(now=(viewer_server.timestamp + timedelta(seconds=60)).isoformat())
    assert stale["status"]["status"] == "stale"
    assert stale["metadata"]["fresh"] is False
    assert stale["channels"]["emonio_total_active_power_w"]["quality"] == "stale"


def test_live_viewer_api_source_handles_invalid_quality_missing_device_and_unavailable(
        viewer_server):
    source = EmonioViewerApiSource(
        viewer_url=viewer_server.url, device_id="emonio-test", max_age_s=10)
    viewer_server.payloads["/api/v1/devices/emonio-test"]["quality"] = "INVALID"
    invalid = source.read(now=viewer_server.timestamp.isoformat())
    assert invalid["status"]["status"] == "invalid_quality"
    assert invalid["channels"] == {}
    assert invalid["metadata"]["fresh"] is False
    # Restore quality and test unknown configured device (no automatic device selection).
    viewer_server.update_defaults()
    missing = EmonioViewerApiSource(
        viewer_url=viewer_server.url, device_id="unknown-device").read(
            now=viewer_server.timestamp.isoformat())
    assert missing["status"]["status"] == "device_not_found"
    assert missing["channels"] == {}
    assert {item["device_id"] for item in missing["metadata"]["available_devices"]} == {
        "emonio-test", "emonio-other"}
    # Offline Viewer device keeps last sample explicit but marks it stale/offline.
    viewer_server.payloads["/api/v1/devices"][0]["state"] = "OFFLINE"
    viewer_server.payloads["/api/v1/devices/emonio-test"]["state"] = "OFFLINE"
    offline = source.read(now=viewer_server.timestamp.isoformat())
    assert offline["status"]["status"] == "offline"
    assert offline["metadata"]["fresh"] is False
    assert offline["channels"]["emonio_total_active_power_w"]["quality"] == "stale"
    # Viewer unavailable after stop.
    viewer_server.close()
    unavailable = source.read(now=viewer_server.timestamp.isoformat())
    assert unavailable["status"]["status"] == "viewer_unavailable"
    assert unavailable["channels"] == {}
    assert unavailable["metadata"]["fresh"] is False


def test_emonio_viewer_api_config_validation_and_disabled_example(tmp_path):
    example = load_ems_config("config.ems.example.toml")
    assert example.emonio.enabled is False
    assert example.emonio.viewer_url is None
    assert example.emonio.to_dict()["source_type"] in (None, "recording_csv")
    assert validate_viewer_url("http://127.0.0.1:8787/") == "http://127.0.0.1:8787"
    assert validate_viewer_url("http://localhost:8787") == "http://localhost:8787"
    assert validate_device_id("emonio-test_1") == "emonio-test_1"
    for bad in ("http://192.0.2.5:8787", "http://user:pw@127.0.0.1:8787",
                "http://127.0.0.1:8787/api", "http://127.0.0.1:8787?x=1",
                "ftp://127.0.0.1:8787", "http://127.0.0.1:8787 "):
        with pytest.raises(ValueError):
            validate_viewer_url(bad)
    with pytest.raises(ValueError):
        validate_device_id("bad/device")
    base = f'''
[ems]
enabled = true
mode = "shadow"
decision_interval_s = 1.0
database = "{tmp_path / 'ems.sqlite'}"
retention_hours = 24
[ems.limits]
max_charge_w = 1000
max_discharge_w = 1000
max_grid_import_w = 2000
max_grid_export_w = 2000
[ems.emonio]
enabled = true
viewer_url = "http://127.0.0.1:8787"
device_id = "emonio-test"
max_age_s = 12
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous"]
'''
    path = tmp_path / "config.toml"
    path.write_text(base)
    loaded = load_ems_config(path)
    assert loaded.emonio.viewer_url == "http://127.0.0.1:8787"
    assert loaded.emonio.device_id == "emonio-test"
    assert loaded.emonio.request_timeout_s == 2.5
    assert loaded.emonio.to_dict()["source_type"] == "viewer_api"
    path.write_text(base.replace('device_id = "emonio-test"\n', ''))
    with pytest.raises(ValueError, match="explicit device_id"):
        load_ems_config(path)
    path.write_text(base.replace('viewer_url = "http://127.0.0.1:8787"',
                                 'viewer_url = "http://192.0.2.5:8787"'))
    with pytest.raises(ValueError, match="local Emonio Viewer"):
        load_ems_config(path)


def test_emonio_live_and_supervised_regulation_inspection_routes(
        tmp_path, viewer_server):
    from test_interactive_control import _service

    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    base = default_disabled_config()
    runtime.ems_config = replace(
        base, enabled=True,
        emonio=EmsEmonioConfig(enabled=True, viewer_url=viewer_server.url,
                               device_id="emonio-test", max_age_s=30),
        regulation=SupervisedRegulationConfig(enabled=False))

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            live = await (await client.get("/api/v1/emonio/live")).json()
            assert live["contract"] == "emonio_live_viewer_feed_v1"
            assert live["enabled"] is True
            assert live["configured_source"] == "viewer_api"
            assert live["physical_control"] is False
            assert live["independent_measurement_source"] is True
            assert live["not_sofare_measurement"] is True
            assert live["status"] == "available"
            assert live["fresh"] is True
            assert live["phase_mapping"] == {"A": "L1", "B": "L2", "C": "L3"}
            assert live["phase_alignment"][0]["mapped_phase"] == "L1"
            assert live["metadata"]["source"] == "emonio_viewer_live_api"
            assert live["channels"]["emonio_total_active_power_w"]["value"] == 102.5
            assert live["provenance"]["read_only_http_get_only"] is True
            disabled = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
            assert disabled["contract"] == (
                "ems_supervised_regulation_inspection_v1")
            assert disabled["physical_control"] is False
            assert disabled["physical_write_capability"] is False
            assert disabled["requires_existing_control_authorization"] is True
            assert disabled["last_evaluation"]["status"] == "disabled"
            assert "regulation_disabled" in disabled["last_evaluation"]["blockers"]

            runtime.ems_config = replace(
                runtime.ems_config,
                regulation=SupervisedRegulationConfig(
                    enabled=True, target_pcc_w=0, deadband_w=10,
                    max_step_w=100, min_update_interval_s=1.0,
                    require_independent_emonio=True, required_operating_mode=3))
            advisory = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
            assert advisory["configured_enabled"] is True
            assert advisory["evaluation_source"] == (
                "on_demand_read_only_evaluation")
            assert advisory["physical_transmission"] is False
            assert advisory["physical_write_capability"] is False
            last = advisory["last_evaluation"]
            assert last["on_demand_read_only_evaluation"] is True
            assert last["not_persisted_by_inspection"] is True
            assert last["status"] == "blocked"
            # Synthetic evidence is Self-use (mode 0); exact blocker is exposed.
            assert "passive_mode_required" in last["blockers"]
            assert last["proposal"] is None
            # Only GETs to the fake Viewer and no device writes occurred.
            assert {method for method, _ in viewer_server.requests} == {"GET"}
            assert runtime.interactive_control.state(home.id) and \
                runtime.interactive_control.state(home.id)["session"] is None
        finally:
            await client.close()

    asyncio.run(run())
