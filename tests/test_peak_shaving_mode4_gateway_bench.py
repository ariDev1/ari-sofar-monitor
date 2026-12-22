"""End-to-end ARI Mode 4 sequence over virtual PTY serial + production gateway."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command.bench_slave import VirtualSerialBench
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.gateway.config import load_gateway_config
from ari_sofar.gateway.protocol import PROTOCOL_VERSION
from ari_sofar.gateway.server import create_gateway_app
from ari_sofar.web.keys import RUNTIME

from test_peak_shaving_control import (
    _enable_peak_class_b, _peak_b_authorization, _seed_peak_thresholds,
)
from test_unbalanced_support_physical import (
    DummyOwnership, RecordingAcquisitionControl, _gateway_config_files,
    _http, _make_physical_service, _seed_zero_schedule,
)


def _proposed_ari_rules():
    """Rules matching the proposed live ARI gateway config for Mode 4."""
    return [
        {"register_address": 0x1038, "width": 1, "function_code": 16,
         "allowed_values": [0, 1]},
        {"register_address": 0x1104, "width": 1, "function_code": 16,
         "allowed_values": [0, 1]},
        {"register_address": 0x1110, "width": 1, "function_code": 16,
         "allowed_values": [0, 3, 4]},
        {"register_address": 0x1187, "width": 6, "function_code": 16,
         "gdes_min_w": -500, "gdes_max_w": 400,
         "blo_min_w": -200, "blo_max_w": 400,
         "bup_min_w": 0, "bup_max_w": 400,
         "require_blo_le_bup": True},
        {"register_address": 0x1105, "width": 5, "function_code": 16,
         "field_bounds": {
             "power_control_flags": [0, 7],
             "active_export_limit_raw": [0, 1000],
             "active_import_limit_raw": [0, 1000],
             "reactive_power_setpoint_raw": [-1000, 1000],
             "power_factor_setpoint_raw": [-100, 100]}},
        {"register_address": 0x1023, "width": 2, "function_code": 16,
         "field_bounds": {
             "feed_in_limitation_mode": [0, 1],
             "feed_in_power_limit_w": [0, 500]}},
        {"register_address": 0x1130, "width": 4, "function_code": 16,
         "field_bounds": {
             "peak_shaving_threshold_1_w": [100, 65535],
             "peak_shaving_threshold_2_w": [100, 65535]}},
    ]


def _start_gateway(config):
    app = create_gateway_app(
        config, token="read-token", command_token="write-token")
    loop = asyncio.new_event_loop()
    ready = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = TestServer(app)
            await runner.start_server()
            ready["port"] = runner.port
            ready["runner"] = runner

        loop.run_until_complete(start())
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    for _ in range(200):
        if "port" in ready:
            break
        time.sleep(0.01)
    assert "port" in ready

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()

    return ready["port"], stop


def test_mode4_full_sequence_actual_virtual_serial_modbus_gateway_bench(tmp_path):
    pytest.importorskip("serial")
    bank = SimulatedRegisterBank(
        peak_shaving_profile="V120005",
        registers={0x1130: 0, 0x1131: 0, 0x1132: 0, 0x1133: 0, 0x1110: 0})
    with VirtualSerialBench(slave_id=1, register_bank=bank) as bench:
        config_path, _, _, _ = _gateway_config_files(
            tmp_path, rules=_proposed_ari_rules())
        # Bind the gateway config to the actual virtual PTY slave instead of
        # any production serial path.
        text = config_path.read_text().replace(
            "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
            bench.slave_path)
        config_path.write_text(text)
        config = load_gateway_config(config_path)
        assert config.command.rule_for(0x1110, 1).allowed_values == (0, 3, 4)
        assert config.command.rule_for(0x1130, 4).kind == (
            "peak_shaving_thresholds")
        gateway_port, stop_gateway = _start_gateway(config)
        app = None
        try:
            app, home, lab, production = _make_physical_service(tmp_path)
            _seed_zero_schedule(production, home.id)
            _seed_peak_thresholds(production, home.id, 0, 0)
            runtime = app[RUNTIME]
            manager = runtime.interactive_control
            settings = runtime.settings
            devices = []
            for device in settings.devices:
                if device.id == "inverter_home":
                    device = replace(
                        device, port=gateway_port,
                        control_peak_shaving_persistent_configuration_accepted=True,
                        control_peak_shaving_decision_reference=(
                            "ARI-DEC-PEAK-20261222"))
                devices.append(device)
            runtime.settings = replace(settings, devices=tuple(devices))
            auth_path = _peak_b_authorization(tmp_path)
            auth_data = json.loads(auth_path.read_text())
            auth_data["gateway_port"] = gateway_port
            auth_path.write_text(json.dumps(auth_data))
            auth_path.chmod(0o600)
            manager.physical_authorization_path = auth_path
            manager.physical_client_factory = None
            manager.physical_post_write_wait_s = 0.0
            manager.physical_apply_recovery_wait_s = 0.0
            manager.allow_peak_shaving_threshold_writes = False

            def probe(_device):
                status_code, status_payload = _http(
                    gateway_port, "GET", "/v1/status", token="read-token")
                assert status_code == 200
                return {
                    "status": status_payload, "probe_status": "ok",
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                    "error": None,
                }

            manager.gateway_command_capability_probe = probe
            runtime.ownership = DummyOwnership()
            runtime.controls[home.id] = RecordingAcquisitionControl()

            async def run():
                client = TestClient(TestServer(app))
                await client.start_server()
                try:
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{home.id}/control")).json()
                    setup = state["manual_research"]["authorization_setup"]
                    assert setup["peak_shaving_mode"]["available"] is True
                    # Self-use 0 baseline.
                    assert state["manual_research"]["mode_control"][
                        "actual_physical_mode"] == 0
                    assert bank.get_u16(0x1110) == 0

                    session = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session",
                        json={"operator": "bench-operator",
                              "experiment_id": "ari-mode4-bench"})).json()
                    assert session["request_status"] == "success", session
                    audit_id = session["session"]["audit_session_id"]

                    # Persistent threshold configuration in verified Self-use 0.
                    proposed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {
                            "peak_shaving_threshold_1_w": 300,
                            "peak_shaving_threshold_2_w": 400}})).json()
                    assert proposed["request_status"] == "success", proposed
                    threshold_review = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/review",
                        json={})).json()
                    assert threshold_review["review"]["executable"] is True, (
                        threshold_review["review"]["non_executable_reasons"])
                    threshold_applied = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/apply",
                        json={"recovery_wait_s": 0})).json()
                    assert threshold_applied["request_status"] == "success", (
                        threshold_applied)
                    assert threshold_applied["readback"]["raw_words"] == [
                        0, 300, 0, 400]
                    assert threshold_applied["readback"]["match"] is True
                    assert bank.get_peak_shaving_thresholds() == (300, 400)
                    assert bank.get_u16(0x1110) == 0

                    # Peak Shaving 4 after thresholds verified in Self-use.
                    mode_proposed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {"energy_storage_mode": 4}})).json()
                    assert mode_proposed["request_status"] == "success", (
                        mode_proposed)
                    mode_review = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/review",
                        json={})).json()
                    assert mode_review["review"]["executable"] is True, (
                        mode_review["review"]["non_executable_reasons"])
                    mode_command = mode_review["review"]["commands"][0]
                    assert mode_command["command_type"] == (
                        "prepare_operating_mode_transition")
                    assert mode_command["raw_encoded_words"] == [4]
                    mode_applied = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/apply",
                        json={"recovery_wait_s": 0})).json()
                    assert mode_applied["request_status"] == "success", (
                        mode_applied)
                    assert mode_applied["readback"]["raw_words"] == [4]
                    assert mode_applied["readback"]["value"] == 4
                    assert mode_applied["readback"]["match"] is True
                    assert mode_applied["verified_operating_mode_before"] == 0
                    assert mode_applied["verified_operating_mode_after"] == 4
                    assert bank.get_u16(0x1110) == 4
                    assert bank.get_peak_shaving_thresholds() == (300, 400)
                    state_mode4 = await (await client.get(
                        f"/api/v1/ems/devices/{home.id}/control")).json()
                    assert state_mode4["manual_research"]["mode_control"][
                        "current_verified_mode"] == 4
                    assert state_mode4["control_capabilities"][
                        "operating_mode_compatibility"]["current_mode"] == 4

                    # Restore & finish: original Self-use 0, thresholds retained.
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/restore",
                        json={"recovery_wait_s": 0})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert [step["kind"] for step in
                            restored["restoration_steps"]] == [
                        "operating_mode"]
                    assert restored["readback"]["raw_words"] == [0]
                    assert restored["readback"]["value"] == 0
                    assert restored["current_verified_values"][
                        "energy_storage_mode"] == 0
                    assert restored["persistent_thresholds_retained"] is True
                    assert restored["original_threshold_values"] == {
                        "peak_shaving_threshold_1_w": 0,
                        "peak_shaving_threshold_2_w": 0}
                    assert restored["retained_threshold_values"] == {
                        "peak_shaving_threshold_1_w": 300,
                        "peak_shaving_threshold_2_w": 400}
                    assert bank.get_u16(0x1110) == 0
                    assert bank.get_peak_shaving_thresholds() == (300, 400)
                    audit = ControlAuditStore(
                        tmp_path / "ari-sofar-control-audit.sqlite")
                    try:
                        assert audit.verify_chain(audit_id) is True
                        events = audit.physical_events(audit_id)
                        assert any(
                            item["event_type"] ==
                            "persistent_peak_shaving_thresholds_retained"
                            for item in events)
                        retained = next(
                            item["payload"] for item in events
                            if item["event_type"] ==
                            "persistent_peak_shaving_thresholds_retained")
                        assert retained["original_thresholds"] == {
                            "peak_shaving_threshold_1_w": 0,
                            "peak_shaving_threshold_2_w": 0}
                        assert retained["retained_thresholds"] == {
                            "peak_shaving_threshold_1_w": 300,
                            "peak_shaving_threshold_2_w": 400}
                    finally:
                        audit.close()
                    ended = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session/end",
                        json={"revoke_authorization": True})).json()
                    assert ended["request_status"] == "success", ended
                    assert not auth_path.exists()
                    # The emulated serial slave observed real FC16 frames for
                    # both persistent thresholds and mode 4 then mode 0.
                    write_values = [
                        item["parsed_request"].get("register_address")
                        for item in bench.slave.requests
                        if item.get("parsed_request", {}).get(
                            "function_code") == 16]
                    assert 0x1130 in write_values
                    assert write_values.count(0x1110) >= 2
                finally:
                    await client.close()

            asyncio.run(run())
        finally:
            stop_gateway()


def test_mode4_valid_original_class_b_incident_restore_retains_thresholds(
        tmp_path):
    """Regression for 2026-12-22 22:24:55 with valid original 200/200 W."""
    from datetime import timedelta
    from test_unbalanced_support_physical import _seed_energy_storage_mode
    pytest.importorskip("serial")
    bank = SimulatedRegisterBank(
        peak_shaving_profile="V120005", registers={0x1110: 0})
    bank.set_peak_shaving(0x1130, 200, 200)
    with VirtualSerialBench(slave_id=1, register_bank=bank) as bench:
        config_path, _, _, _ = _gateway_config_files(
            tmp_path, rules=_proposed_ari_rules())
        text = config_path.read_text().replace(
            "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
            bench.slave_path)
        config_path.write_text(text)
        config = load_gateway_config(config_path)
        gateway_port, stop_gateway = _start_gateway(config)
        try:
            app, home, lab, production = _make_physical_service(tmp_path)
            _seed_zero_schedule(production, home.id)
            _seed_peak_thresholds(production, home.id, 200, 200)
            runtime = app[RUNTIME]
            manager = runtime.interactive_control
            settings = runtime.settings
            devices = []
            for device in settings.devices:
                if device.id == "inverter_home":
                    device = replace(
                        device, port=gateway_port,
                        control_peak_shaving_persistent_configuration_accepted=True,
                        control_peak_shaving_decision_reference=(
                            "ARI-DEC-PEAK-20261222"))
                devices.append(device)
            runtime.settings = replace(settings, devices=tuple(devices))
            auth_path = _peak_b_authorization(
                tmp_path, auth_id="peak-b-incident-bench")
            auth_data = json.loads(auth_path.read_text())
            auth_data["gateway_port"] = gateway_port
            auth_data["allowed_commands"].append({
                "kind": "passive_schedule", "register_address": 0x1187,
                "width": 6, "function_code": 16,
                "gdes_min_w": 0, "gdes_max_w": 0,
                "blo_min_w": -200, "blo_max_w": 400,
                "bup_min_w": 0, "bup_max_w": 400,
                "require_blo_le_bup": True})
            auth_path.write_text(json.dumps(auth_data))
            auth_path.chmod(0o600)
            manager.physical_authorization_path = auth_path
            manager.physical_client_factory = None
            manager.physical_post_write_wait_s = 0.0
            manager.physical_apply_recovery_wait_s = 0.0
            manager.allow_peak_shaving_threshold_writes = False

            def probe(_device):
                status_code, status_payload = _http(
                    gateway_port, "GET", "/v1/status", token="read-token")
                assert status_code == 200
                return {
                    "status": status_payload, "probe_status": "ok",
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                    "error": None,
                }

            manager.gateway_command_capability_probe = probe
            runtime.ownership = DummyOwnership()
            acquisition = RecordingAcquisitionControl()
            runtime.controls[home.id] = acquisition

            async def run():
                client = TestClient(TestServer(app))
                await client.start_server()
                try:
                    session = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session",
                        json={"operator": "bench-operator",
                              "experiment_id": "ari-incident-9-31"})).json()
                    assert session["request_status"] == "success", session
                    assert session["session"][
                        "peak_restoration_classification"].startswith("B_")
                    assert session["session"][
                        "peak_shaving_persistent_retention_selected"] is True
                    audit_id = session["session"]["audit_session_id"]

                    for values, label in (
                        ({"peak_shaving_threshold_1_w": 100,
                          "peak_shaving_threshold_2_w": 300}, "thresholds"),
                        ({"energy_storage_mode": 4}, "mode4"),
                        ({"energy_storage_mode": 3}, "mode3"),
                        ({"gdes_w": 0, "blo_w": 100, "bup_w": 400}, "schedule"),
                    ):
                        proposed = await (await client.post(
                            f"/api/v1/ems/devices/{home.id}/control/propose",
                            json={"values": values})).json()
                        assert proposed["request_status"] == "success", (
                            label, proposed)
                        reviewed = await (await client.post(
                            f"/api/v1/ems/devices/{home.id}/control/review",
                            json={})).json()
                        assert reviewed["review"]["executable"] is True, (
                            label, reviewed["review"]["non_executable_reasons"])
                        applied = await (await client.post(
                            f"/api/v1/ems/devices/{home.id}/control/apply",
                            json={"recovery_wait_s": 0})).json()
                        assert applied["request_status"] == "success", (
                            label, applied)
                    assert bank.get_peak_shaving_thresholds() == (100, 300)
                    assert bank.get_u16(0x1110) == 3

                    # Delayed stale auxiliary telemetry still reporting mode 3
                    # with an older observation timestamp. The next mode change
                    # must be confirmed by authoritative readback, not this row.
                    _seed_energy_storage_mode(
                        production, home.id, 3,
                        at=datetime.now(timezone.utc) - timedelta(seconds=30))

                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/restore",
                        json={"recovery_wait_s": 0})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert [step["kind"] for step in
                            restored["restoration_steps"]] == [
                        "passive_schedule", "operating_mode"]
                    assert restored["persistent_thresholds_retained"] is True
                    assert restored["original_threshold_values"] == {
                        "peak_shaving_threshold_1_w": 200,
                        "peak_shaving_threshold_2_w": 200}
                    assert restored["retained_threshold_values"] == {
                        "peak_shaving_threshold_1_w": 100,
                        "peak_shaving_threshold_2_w": 300}
                    assert bank.get_u16(0x1110) == 0
                    assert bank.get_peak_shaving_thresholds() == (100, 300)
                    assert bank.get_u16(0x1187) == 0
                    assert bank.get_u16(0x1189) == 0
                    assert bank.get_u16(0x118B) == 0
                    assert acquisition.requested is True
                    assert acquisition.actual == "online"
                    audit = ControlAuditStore(
                        tmp_path / "ari-sofar-control-audit.sqlite")
                    try:
                        retained = [
                            item["payload"] for item in audit.physical_events(audit_id)
                            if item["event_type"] ==
                            "persistent_peak_shaving_thresholds_retained"]
                        assert retained
                        assert retained[-1]["original_thresholds"] == {
                            "peak_shaving_threshold_1_w": 200,
                            "peak_shaving_threshold_2_w": 200}
                        assert retained[-1]["retained_thresholds"] == {
                            "peak_shaving_threshold_1_w": 100,
                            "peak_shaving_threshold_2_w": 300}
                    finally:
                        audit.close()
                    ended = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session/end",
                        json={"revoke_authorization": True})).json()
                    assert ended["request_status"] == "success", ended
                finally:
                    await client.close()

            asyncio.run(run())
        finally:
            stop_gateway()
