"""End-to-end ARI/Labor Mode 4 sequences over virtual PTY serial + gateway."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.acquisition import run_worker
from ari_sofar.command.bench_slave import VirtualSerialBench
from ari_sofar.command.unbalanced_support import PEAK_SHAVING_COMMAND_TYPE
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.ems.simulator import encode_passive_setpoints
from ari_sofar.gateway.config import load_gateway_config
from ari_sofar.gateway.protocol import PROTOCOL_VERSION
from ari_sofar.gateway.server import create_gateway_app
from ari_sofar.storage import Store
from ari_sofar.web.keys import RUNTIME

from test_interactive_control import _add_aux
from test_peak_shaving_control import (
    _enable_peak_class_b, _peak_b_authorization, _seed_peak_thresholds,
)
from test_unbalanced_support_physical import (
    DummyOwnership, LoadSyntheticTransport, RecordingAcquisitionControl, V06,
    _gateway_config_files, _http, _make_physical_service,
    _seed_energy_storage_mode, _seed_zero_schedule, _write_authorization,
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
                    threshold_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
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
                    mode_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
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
                        applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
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


def _configure_mode4_bench_service(
        tmp_path, gateway_port, *, first=200, second=200,
        class_b=True, auth=None):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_peak_thresholds(production, home.id, first, second)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    settings = runtime.settings
    devices = []
    for device in settings.devices:
        if device.id == "inverter_home":
            updates = {"port": gateway_port}
            if class_b:
                updates.update(
                    control_peak_shaving_persistent_configuration_accepted=True,
                    control_peak_shaving_decision_reference=(
                        "ARI-DEC-PEAK-20261222"))
            device = replace(device, **updates)
        devices.append(device)
    runtime.settings = replace(settings, devices=tuple(devices))
    auth_path = auth or _peak_b_authorization(tmp_path)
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
    return app, home, production, manager, auth_path


def test_peak_shaving_independent_threshold_edits_virtual_serial_gateway_bench(
        tmp_path):
    pytest.importorskip("serial")
    bank = SimulatedRegisterBank(
        peak_shaving_profile="V120005",
        registers={0x1130: 0, 0x1131: 0, 0x1132: 0, 0x1133: 0, 0x1110: 0})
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
            app, home, production, manager, auth_path = \
                _configure_mode4_bench_service(
                    tmp_path, gateway_port, first=200, second=200)

            async def run():
                client = TestClient(TestServer(app))
                await client.start_server()
                try:
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{home.id}/control")).json()
                    assert state["peak_shaving_control"]["actual"] == {
                        "peak_shaving_threshold_1_w": 200,
                        "peak_shaving_threshold_2_w": 200}
                    session = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session",
                        json={"operator": "bench-operator",
                              "experiment_id": "peak-independent-9-32"})).json()
                    assert session["request_status"] == "success", session
                    audit_id = session["session"]["audit_session_id"]

                    async def propose_review_apply(values, label):
                        proposed = await (await client.post(
                            f"/api/v1/ems/devices/{home.id}/control/propose",
                            json={"values": values})).json()
                        assert proposed["request_status"] == "success", (
                            label, proposed)
                        reviewed = await (await client.post(
                            f"/api/v1/ems/devices/{home.id}/control/review",
                            json={})).json()
                        return proposed, reviewed

                    # Import-only change: unchanged export 200 W is preserved in
                    # the complete atomic four-word FC16 command.
                    proposed, reviewed = await propose_review_apply(
                        {"peak_shaving_threshold_1_w": 100}, "import-only")
                    assert proposed["changed_values"] == {
                        "peak_shaving_threshold_1_w": 100}
                    assert proposed["proposed_values"][
                        "peak_shaving_threshold_2_w"] == 200
                    review = reviewed["review"]
                    assert review["executable"] is True, (
                        review["non_executable_reasons"])
                    assert review["changes"] == {
                        "peak_shaving_threshold_1_w": {
                            "original": 200, "proposed": 100,
                            "captured_original": 200}}
                    command = review["commands"][0]
                    assert command["command_type"] == PEAK_SHAVING_COMMAND_TYPE
                    assert command["register_width"] == 4
                    assert command["raw_encoded_words"] == [0, 100, 0, 200]
                    applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert applied["readback"]["raw_words"] == [0, 100, 0, 200]
                    assert applied["readback"]["match"] is True
                    assert applied["readback"]["decoded"] == {
                        "peak_shaving_threshold_1_w": 100,
                        "peak_shaving_threshold_2_w": 200}
                    assert applied["current_verified_values"][
                        "peak_shaving_threshold_1_w"] == 100
                    assert applied["current_verified_values"][
                        "peak_shaving_threshold_2_w"] == 200
                    assert bank.get_peak_shaving_thresholds() == (100, 200)

                    # Export-only edit later in the same session preserves the
                    # newly verified import threshold 100 W.
                    proposed, reviewed = await propose_review_apply(
                        {"peak_shaving_threshold_2_w": 300}, "export-only")
                    assert proposed["changed_values"] == {
                        "peak_shaving_threshold_2_w": 300}
                    review = reviewed["review"]
                    assert review["executable"] is True, (
                        review["non_executable_reasons"])
                    command = review["commands"][0]
                    assert command["raw_encoded_words"] == [0, 100, 0, 300]
                    applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert applied["readback"]["raw_words"] == [0, 100, 0, 300]
                    assert applied["readback"]["decoded"] == {
                        "peak_shaving_threshold_1_w": 100,
                        "peak_shaving_threshold_2_w": 300}
                    assert bank.get_peak_shaving_thresholds() == (100, 300)

                    # Both thresholds changed simultaneously remains allowed.
                    proposed, reviewed = await propose_review_apply(
                        {"peak_shaving_threshold_1_w": 150,
                         "peak_shaving_threshold_2_w": 350}, "both")
                    assert proposed["changed_values"] == {
                        "peak_shaving_threshold_1_w": 150,
                        "peak_shaving_threshold_2_w": 350}
                    review = reviewed["review"]
                    assert review["executable"] is True, (
                        review["non_executable_reasons"])
                    assert review["commands"][0]["raw_encoded_words"] == [
                        0, 150, 0, 350]
                    applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert bank.get_peak_shaving_thresholds() == (150, 350)
                    threshold_writes = [
                        item["parsed_request"]["words"]
                        for item in bench.slave.requests
                        if item.get("parsed_request", {}).get(
                            "function_code") == 16
                        and item["parsed_request"].get("register_address") ==
                        0x1130]
                    assert threshold_writes == [
                        [0, 100, 0, 200],
                        [0, 100, 0, 300],
                        [0, 150, 0, 350]]

                    # Neither changed: review reports no changes and Apply
                    # performs no write.
                    proposed, reviewed = await propose_review_apply(
                        {"peak_shaving_threshold_1_w": 150,
                         "peak_shaving_threshold_2_w": 350}, "unchanged")
                    assert proposed["changed_values"] == {}
                    assert reviewed["review"]["status"] == "no_changes"
                    assert reviewed["review"]["executable"] is False
                    assert reviewed["review"]["commands"] == []
                    unchanged = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert unchanged["request_status"] == "failure"
                    assert unchanged["executed"] is False
                    assert unchanged["physical_transmission"] is False
                    assert bank.get_peak_shaving_thresholds() == (150, 350)

                    # Mixed threshold + mode command is refused before any write.
                    proposed, reviewed = await propose_review_apply(
                        {"peak_shaving_threshold_1_w": 120,
                         "energy_storage_mode": 4}, "mixed")
                    assert proposed["request_status"] == "success"
                    mixed_review = reviewed["review"]
                    assert mixed_review["executable"] is False
                    assert mixed_review["non_executable_reasons"] == [
                        "Proposal must contain exactly one reviewed command: "
                        "Passive schedule, operating mode, or Unbalanced Support."]
                    mixed_apply = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert mixed_apply["request_status"] == "failure"
                    assert mixed_apply["physical_transmission"] is False
                    assert bank.get_peak_shaving_thresholds() == (150, 350)
                    assert bank.get_u16(0x1110) == 0

                    # Clear the mixed proposal, then configure mode 4 after
                    # thresholds are verified in Self-use.
                    reset = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {
                            "energy_storage_mode": 0,
                            "peak_shaving_threshold_1_w": 150,
                            "peak_shaving_threshold_2_w": 350}})).json()
                    assert reset["request_status"] == "success", reset
                    assert reset["changed_values"] == {}
                    proposed, reviewed = await propose_review_apply(
                        {"energy_storage_mode": 4}, "mode4")
                    assert reviewed["review"]["executable"] is True, (
                        reviewed["review"]["non_executable_reasons"])
                    assert reviewed["review"]["commands"][0][
                        "raw_encoded_words"] == [4]
                    mode_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert mode_applied["request_status"] == "success", (
                        mode_applied)
                    assert mode_applied["readback"]["raw_words"] == [4]
                    assert bank.get_u16(0x1110) == 4
                    assert bank.get_peak_shaving_thresholds() == (150, 350)

                    # Threshold edit while Peak Shaving mode 4 is active is
                    # refused by preflight; no threshold write is transmitted.
                    proposed, reviewed = await propose_review_apply(
                        {"peak_shaving_threshold_1_w": 120}, "mode4-refuse")
                    refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert refused["request_status"] == "failure"
                    assert refused["physical_transmission"] is False
                    assert "peak_shaving_thresholds_require_self_use_mode_order" in {
                        item["code"] for item in refused.get("blockers", [])}
                    assert bank.get_peak_shaving_thresholds() == (150, 350)
                    assert bank.get_u16(0x1110) == 4

                    # Classification-B restoration restores original mode only
                    # and intentionally retains configured thresholds.
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/restore",
                        json={"recovery_wait_s": 0})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert [step["kind"] for step in
                            restored["restoration_steps"]] == ["operating_mode"]
                    assert restored["persistent_thresholds_retained"] is True
                    assert restored["original_threshold_values"] == {
                        "peak_shaving_threshold_1_w": 200,
                        "peak_shaving_threshold_2_w": 200}
                    assert restored["retained_threshold_values"] == {
                        "peak_shaving_threshold_1_w": 150,
                        "peak_shaving_threshold_2_w": 350}
                    assert restored["readback"]["raw_words"] == [0]
                    assert bank.get_u16(0x1110) == 0
                    assert bank.get_peak_shaving_thresholds() == (150, 350)
                    assert [
                        item["parsed_request"]["words"]
                        for item in bench.slave.requests
                        if item.get("parsed_request", {}).get(
                            "function_code") == 16
                        and item["parsed_request"].get("register_address") ==
                        0x1130] == threshold_writes

                    audit = ControlAuditStore(
                        tmp_path / "ari-sofar-control-audit.sqlite")
                    try:
                        assert audit.verify_chain(audit_id) is True
                        retained = [
                            item["payload"] for item in
                            audit.physical_events(audit_id)
                            if item["event_type"] ==
                            "persistent_peak_shaving_thresholds_retained"]
                        assert retained
                        assert retained[-1]["retained_thresholds"] == {
                            "peak_shaving_threshold_1_w": 150,
                            "peak_shaving_threshold_2_w": 350}
                    finally:
                        audit.close()
                    ended = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session/end",
                        json={"revoke_authorization": True})).json()
                    assert ended["request_status"] == "success", ended
                    assert not auth_path.exists()
                finally:
                    await client.close()

            asyncio.run(run())
        finally:
            stop_gateway()


def test_standard_passive_virtual_serial_gateway_bench_without_peak_authorization(
        tmp_path):
    pytest.importorskip("serial")
    bank = SimulatedRegisterBank(
        peak_shaving_profile="V120005",
        registers={0x1130: 0, 0x1131: 0, 0x1132: 0, 0x1133: 0,
                   0x1110: 0})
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
            auth_path = _write_authorization(
                tmp_path,
                authorization_id="standard-passive-bench-9-32",
                allowed_commands=[
                    {"kind": "operating_mode",
                     "register_address": 0x1110, "width": 1,
                     "function_code": 16, "allowed_values": [0, 3]},
                    {"kind": "passive_schedule",
                     "register_address": 0x1187, "width": 6,
                     "function_code": 16,
                     "gdes_min_w": -500, "gdes_max_w": 400,
                     "blo_min_w": -200, "blo_max_w": 400,
                     "bup_min_w": 0, "bup_max_w": 400,
                     "require_blo_le_bup": True}])
            auth_data = json.loads(auth_path.read_text())
            auth_data["max_commands"] = 20
            auth_data["max_session_duration_s"] = 3600
            auth_path.write_text(json.dumps(auth_data))
            auth_path.chmod(0o600)
            app, home, production, manager, auth_path = \
                _configure_mode4_bench_service(
                    tmp_path, gateway_port, first=200, second=200,
                    class_b=True, auth=auth_path)

            async def run():
                client = TestClient(TestServer(app))
                await client.start_server()
                try:
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{home.id}/control")).json()
                    assert state["peak_shaving_control"]["available"] is False
                    assert state["peak_shaving_control"]["actual"] == {
                        "peak_shaving_threshold_1_w": 200,
                        "peak_shaving_threshold_2_w": 200}
                    session = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session",
                        json={"operator": "bench-operator",
                              "experiment_id": "passive-bench-9-32"})).json()
                    assert session["request_status"] == "success", session

                    proposed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {"energy_storage_mode": 3}})).json()
                    assert proposed["request_status"] == "success", proposed
                    reviewed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/review",
                        json={})).json()
                    assert reviewed["review"]["executable"] is True, (
                        reviewed["review"]["non_executable_reasons"])
                    applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert bank.get_u16(0x1110) == 3
                    assert bank.get_peak_shaving_thresholds() == (200, 200)

                    proposed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {"gdes_w": -100, "blo_w": 100,
                                         "bup_w": 400}})).json()
                    assert proposed["request_status"] == "success", proposed
                    reviewed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/review",
                        json={})).json()
                    assert reviewed["review"]["executable"] is True, (
                        reviewed["review"]["non_executable_reasons"])
                    applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert bank.read_words(0x1187, 6) == [
                        0xFFFF, 0xFF9C, 0, 100, 0, 400]
                    assert bank.get_peak_shaving_thresholds() == (200, 200)

                    # A Peak Shaving edit without the explicit authorization
                    # scope stays refused and never writes 0x1130/4.
                    proposed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {
                            "peak_shaving_threshold_1_w": 100}})).json()
                    assert proposed["request_status"] == "success", proposed
                    reviewed = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/review",
                        json={})).json()
                    peak_review = reviewed["review"]
                    assert peak_review["executable"] is False
                    assert peak_review["non_executable_reasons"] == [
                        "Active authorization lacks the exact 0x1130/4 Peak "
                        "Shaving thresholds block scope."]
                    refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                    assert refused["request_status"] == "failure"
                    assert refused["physical_transmission"] is False
                    assert bank.get_peak_shaving_thresholds() == (200, 200)
                    assert not any(
                        item.get("parsed_request", {}).get("function_code") == 16
                        and item["parsed_request"].get("register_address") ==
                        0x1130
                        for item in bench.slave.requests)

                    # Reset the refused threshold proposal and restore the
                    # standard Passive schedule and mode normally.
                    reset = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {
                            "peak_shaving_threshold_1_w": 200,
                            "peak_shaving_threshold_2_w": 200}})).json()
                    assert reset["request_status"] == "success", reset
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/restore",
                        json={"recovery_wait_s": 0})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert [step["kind"] for step in
                            restored["restoration_steps"]] == [
                        "passive_schedule", "operating_mode"]
                    assert bank.get_u16(0x1110) == 0
                    assert bank.read_words(0x1187, 6) == [0] * 6
                    assert bank.get_peak_shaving_thresholds() == (200, 200)
                    assert not any(
                        item.get("parsed_request", {}).get("function_code") == 16
                        and item["parsed_request"].get("register_address") ==
                        0x1130
                        for item in bench.slave.requests)
                    ended = await (await client.post(
                        f"/api/v1/ems/devices/{home.id}/control/session/end",
                        json={"revoke_authorization": True})).json()
                    assert ended["request_status"] == "success", ended
                finally:
                    await client.close()

            asyncio.run(run())
        finally:
            stop_gateway()




def test_labor_mode4_mode_only_transitions_restore_preserves_thresholds_bench(
        tmp_path):
    """Labor V112351 Peak 4 -> Passive 3 / Self-use 0 -> Restore 4.

    Operating-mode selection/restoration is authorized independently from
    persistent threshold modification: Labor has no peak_shaving_thresholds
    commissioning or acceptance, the gateway has no 0x1130/4 rule, and the
    preserved original thresholds [0, 100] receive zero writes throughout.
    """
    pytest.importorskip("serial")
    bank = SimulatedRegisterBank(
        peak_shaving_profile="V112351", registers={0x1110: 4})
    bank.set_peak_shaving(0x1130, 0, 100)
    with VirtualSerialBench(slave_id=1, register_bank=bank) as bench:
        mode_rules = [
            rule for rule in _proposed_ari_rules()
            if rule["register_address"] != 0x1130]
        config_path, _, _, _ = _gateway_config_files(
            tmp_path, rules=mode_rules,
            device_id="inverter_lab", firmware="V112351",
            protocol_version="01.08", channel="inverter_1")
        text = config_path.read_text().replace(
            "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
            bench.slave_path)
        config_path.write_text(text)
        config = load_gateway_config(config_path)
        assert config.command.device_id == "inverter_lab"
        assert config.command.rule_for(0x1110, 1).allowed_values == (0, 3, 4)
        assert config.command.rule_for(0x1130, 4) is None
        gateway_port, stop_gateway = _start_gateway(config)
        try:
            app, _home, lab, production = _make_physical_service(tmp_path)
            runtime = app[RUNTIME]
            manager = runtime.interactive_control
            settings = runtime.settings
            devices = []
            for device in settings.devices:
                if device.id == lab.id:
                    device = replace(
                        device, transport="remote_rtu", address="127.0.0.1",
                        port=gateway_port, gateway_channel="inverter_1",
                        slave_id=1, token_file=str(tmp_path / "read.token"),
                        control_enabled=True,
                        control_commissioned_commands=(
                            "operating_mode", "passive_schedule",
                            "remote_power_block", "feed_in_limit",
                            "remote_on_off"),
                        control_peak_shaving_persistent_configuration_accepted=False,
                        control_peak_shaving_decision_reference="")
                devices.append(device)
            runtime.settings = replace(settings, devices=tuple(devices))
            lab_cfg = next(item for item in runtime.settings.devices
                           if item.id == lab.id)
            store = Store(production)
            try:
                run_worker(lab_cfg, lambda _device: LoadSyntheticTransport(),
                           V06, store, cycles=1)
                keep = store.db.execute(
                    "SELECT cycle_id FROM cycles WHERE device_id=? "
                    "ORDER BY completed_at DESC, cycle_id DESC LIMIT 1",
                    (lab.id,)).fetchone()[0]
                with store.db:
                    for table in ("measurements", "blocks"):
                        store.db.execute(
                            f"DELETE FROM {table} WHERE device_id=? "
                            "AND cycle_id!=?", (lab.id, keep))
                    store.db.execute(
                        "DELETE FROM cycles WHERE device_id=? AND cycle_id!=?",
                        (lab.id, keep))
            finally:
                store.close()
            now = datetime.now(timezone.utc)
            store = Store(production)
            try:
                _add_aux(store, lab.id, now, "diagnostics_fault_status", [
                    ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
                     {"faults": {"active": [], "unknown_active": [],
                                 "read_word_count": 12}}, "success"),
                    ("fault_words_19_30", 0x0432, 12, (0,) * 12,
                     {"faults": {"active": [], "unknown_active": [],
                                 "read_word_count": 12}}, "success"),
                ])
                _add_aux(store, lab.id, now, "diagnostics_bms", [
                    ("bms_realtime", 0x900E, 8, (0,) * 8,
                     {"fields": {
                         "bms_protection_0": {"raw_words": [0], "value": 0},
                         "bms_protection_1": {"raw_words": [0], "value": 0}}},
                     "success"),
                    ("bms_alarms", 0x9016, 2, (0x1000, 0),
                     {"fields": {"bms_alarms": {
                         "raw_words": [4096, 0], "value": 268435456}}},
                     "success"),
                ])
                _add_aux(store, lab.id, now,
                         "diagnostics_battery_limits", [
                             ("battery_current_limits", 0x0644, 2,
                              (1000, 1333), {
                                  "fields": {
                                      "battery_charge_current_limit": {
                                          "value": 10.0, "unit": "A",
                                          "raw_words": [1000]},
                                      "battery_discharge_current_limit": {
                                          "value": 13.33, "unit": "A",
                                          "raw_words": [1333]}}},
                              "success")])
                _add_aux(store, lab.id, now,
                         "diagnostics_battery_configured_limits", [
                             ("battery_configured_limits", 0x104B, 2,
                              (3500, 3500), {
                                  "fields": {
                                      "battery_max_charge_current": {
                                          "value": 35.0, "unit": "A",
                                          "raw_words": [3500]},
                                      "battery_max_discharge_current": {
                                          "value": 35.0, "unit": "A",
                                          "raw_words": [3500]}}},
                              "success")])
            finally:
                store.close()
            _seed_zero_schedule(production, lab.id)
            _seed_peak_thresholds(production, lab.id, 0, 100)
            _seed_energy_storage_mode(production, lab.id, 4)

            template_path = tmp_path / "labor-template.json"
            template_path.write_text(json.dumps({
                "device_id": lab.id, "firmware": "V112351",
                "protocol_version": "01.08",
                "gateway_channel": "inverter_1",
                "gateway_address": "127.0.0.1",
                "gateway_port": gateway_port,
                "expected_serial_path":
                    "/dev/serial/by-id/usb-VIRTUAL-LABOR-if00-port0",
                "command_token_file": str(tmp_path / "command.token"),
            }))
            template_path.chmod(0o600)
            manager.physical_authorization_path = (
                tmp_path / "physical-command-authorization.json")
            manager.physical_authorization_template_path = template_path
            manager.physical_client_factory = None
            manager.physical_post_write_wait_s = 0.0
            manager.physical_refresh_wait_s = 0.0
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

            class _LaborAcquisition(RecordingAcquisitionControl):
                def _refresh_telemetry(self):
                    stamp = datetime.now(timezone.utc).isoformat()
                    with sqlite3.connect(production) as db:
                        db.execute(
                            "UPDATE cycles SET started_at=?,completed_at=? "
                            "WHERE device_id=?",
                            (stamp, stamp, lab.id))
                        for table in ("blocks", "measurements"):
                            db.execute(
                                f"UPDATE {table} SET request_started_at=?,"
                                "response_received_at=? WHERE device_id=?",
                                (stamp, stamp, lab.id))
                        db.execute(
                            "UPDATE auxiliary_blocks SET "
                            "response_received_at=? WHERE snapshot_id IN "
                            "(SELECT snapshot_id FROM auxiliary_snapshots "
                            "WHERE device_id=?)", (stamp, lab.id))
                        db.commit()
            runtime.controls[lab.id] = _LaborAcquisition()

            async def run():
                client = TestClient(TestServer(app))
                await client.start_server()
                try:
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{lab.id}/control")).json()
                    setup = state["manual_research"]["authorization_setup"]
                    compat = state["control_capabilities"][
                        "operating_mode_compatibility"]
                    assert compat["peak_shaving_mode_4_supported"] is True
                    assert compat["allowed_operating_modes"] == [0, 3, 4]
                    assert setup["peak_shaving_mode"]["available"] is True
                    assert setup["peak_shaving_thresholds"]["available"] is False
                    assert setup["peak_shaving_mode"]["gateway_rule"][
                        "allowed_values"] == [0, 3, 4]
                    assert state["manual_research"]["mode_control"][
                        "actual_physical_mode"] == 4
                    assert bank.get_peak_shaving_thresholds() == (0, 100)

                    async def authorize_mode_only():
                        auth = await (await client.post(
                            f"/api/v1/ems/devices/{lab.id}/control/authorization",
                            json={"operator": "bench-operator",
                                  "experiment_id": "labor-mode4-bench",
                                  "max_commands": 8,
                                  "max_session_duration_s": 300,
                                  "operator_on_site": True,
                                  "independent_shutdown_ready": True,
                                  "explicit_write_authorization": True,
                                  "peak_shaving_mode": True})).json()
                        assert auth["request_status"] == "success", auth
                        scopes = {item["kind"]: item for item in
                                  auth["authorization"]["allowed_commands"]}
                        assert scopes["operating_mode"]["allowed_values"] == [
                            0, 3, 4]
                        assert "peak_shaving_thresholds" not in scopes

                    async def run_transition(target_mode, schedule_values,
                                             expected_steps):
                        await authorize_mode_only()
                        session = await (await client.post(
                            f"/api/v1/ems/devices/{lab.id}/control/session",
                            json={"operator": "bench-operator",
                                  "experiment_id": "labor-mode4-bench"})).json()
                        assert session["request_status"] == "success", session
                        audit_id = session["session"]["audit_session_id"]
                        assert session["session"]["original_values"][
                            "energy_storage_mode"] == 4
                        assert session["session"]["original_values"][
                            "peak_shaving_threshold_1_w"] == 0
                        assert session["session"]["original_values"][
                            "peak_shaving_threshold_2_w"] == 100
                        assert session["session"][
                            "peak_shaving_persistent_retention_selected"] is False

                        steps = [
                            ({"energy_storage_mode": target_mode},
                             "mode", 0x1110, [target_mode])]
                        if schedule_values is not None:
                            steps.append((
                                {"gdes_w": schedule_values[0],
                                 "blo_w": schedule_values[1],
                                 "bup_w": schedule_values[2]},
                                "schedule", 0x1187,
                                encode_passive_setpoints(*schedule_values)))
                        for values, label, expected_address, expected_words in steps:
                            proposed = await (await client.post(
                                f"/api/v1/ems/devices/{lab.id}/control/propose",
                                json={"values": values})).json()
                            assert proposed["request_status"] == "success", (
                                label, proposed)
                            reviewed = await (await client.post(
                                f"/api/v1/ems/devices/{lab.id}/control/review",
                                json={})).json()
                            assert reviewed["review"]["executable"] is True, (
                                label,
                                reviewed["review"]["non_executable_reasons"])
                            applied = await (await _phase2c_bound_apply_post(client, lab.id, {"recovery_wait_s": 0})).json()
                            assert applied["request_status"] == "success", (
                                label, applied)
                            assert applied["readback"]["register_address"] == (
                                expected_address)
                            assert applied["readback"]["raw_words"] == (
                                expected_words)
                            assert applied["readback"]["match"] is True
                        assert bank.get_u16(0x1110) == target_mode
                        if schedule_values is not None:
                            assert bank.get_i32(0x1187) == schedule_values[0]
                            assert bank.get_i32(0x1189) == schedule_values[1]
                            assert bank.get_i32(0x118B) == schedule_values[2]
                        assert bank.get_peak_shaving_thresholds() == (0, 100)

                        restored = await (await client.post(
                            f"/api/v1/ems/devices/{lab.id}/control/restore",
                            json={"recovery_wait_s": 0})).json()
                        assert restored["request_status"] == "success", restored
                        assert restored["restoration_verified"] is True
                        assert [step["kind"] for step in
                                restored["restoration_steps"]] == expected_steps
                        assert restored["current_verified_values"][
                            "energy_storage_mode"] == 4
                        assert restored["current_verified_values"]["gdes_w"] == 0
                        assert restored["current_verified_values"]["blo_w"] == 0
                        assert restored["current_verified_values"]["bup_w"] == 0
                        assert restored["current_verified_values"][
                            "peak_shaving_threshold_1_w"] == 0
                        assert restored["current_verified_values"][
                            "peak_shaving_threshold_2_w"] == 100
                        assert bank.get_u16(0x1110) == 4
                        assert bank.read_words(0x1187, 6) == [0] * 6
                        assert bank.get_peak_shaving_thresholds() == (0, 100)
                        audit = ControlAuditStore(
                            tmp_path / "ari-sofar-control-audit.sqlite")
                        try:
                            assert audit.verify_chain(audit_id) is True
                        finally:
                            audit.close()
                        ended = await (await client.post(
                            f"/api/v1/ems/devices/{lab.id}/control/session/end",
                            json={"revoke_authorization": True})).json()
                        assert ended["request_status"] == "success", ended

                    await run_transition(
                        3, (0, 50, 400),
                        ["passive_schedule", "operating_mode"])
                    await run_transition(0, None, ["operating_mode"])

                    writes = [
                        (item["parsed_request"].get("register_address"),
                         item["parsed_request"].get("words"))
                        for item in bench.slave.requests
                        if item.get("parsed_request", {}).get(
                            "function_code") == 16]
                    assert not any(address == 0x1130
                                   for address, _ in writes)
                    assert (0x1110, [3]) in writes
                    assert (0x1110, [0]) in writes
                    assert (0x1110, [4]) in writes
                    assert writes.count((0x1110, [4])) == 2
                    assert (0x1187, [0, 0, 0, 50, 0, 400]) in writes
                    assert (0x1187, [0] * 6) in writes
                finally:
                    await client.close()

            asyncio.run(run())
        finally:
            stop_gateway()

async def _phase2c_bound_apply_post(client, device_id, payload=None):
    """Test-only legacy request adapter; the server still requires real binding."""
    state = await (await client.get(
        f"/api/v1/ems/devices/{device_id}/control")).json()
    session = state.get("session") or {}
    review = session.get("last_review") or {}
    if not review.get("review_id"):
        reviewed = await client.post(
            f"/api/v1/ems/devices/{device_id}/control/review", json={})
        if reviewed.status == 200:
            data = await reviewed.json()
            if isinstance(data.get("state"), dict):
                state = data["state"]
            review = data.get("review") or review
            session = state.get("session") or session
    body = dict(payload or {})
    body.setdefault("expected_device_id", device_id)
    body.setdefault("expected_review_id", review.get("review_id"))
    body.setdefault("expected_session_id", session.get("session_id"))
    return await client.post(
        f"/api/v1/ems/devices/{device_id}/control/apply", json=body)
