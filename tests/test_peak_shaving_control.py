"""Offline tests for declarative Peak Shaving (mode 4 + 0x1130/4) support.

No real device, gateway, serial port, service or database is touched.
Physical threshold writes remain unavailable by default; synthetic tests
explicitly enable the internal test-only flag to exercise the guarded
application/restoration path.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command.unbalanced_support import (
    PEAK_SHAVING_ADDRESS, PEAK_SHAVING_COMMAND_TYPE, PEAK_SHAVING_FIELDS,
    PhysicalCommandError, build_peak_shaving_thresholds_plan,
    decode_peak_shaving_block, encode_peak_shaving_block,
    parse_physical_command_scope, validate_peak_shaving_values,
)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.devices import load_settings
from ari_sofar.gateway.config import GatewayConfigurationError, load_gateway_config
from ari_sofar.storage import Store
from ari_sofar.web.keys import RUNTIME

from test_interactive_control import _add_aux
from test_unbalanced_support_physical import (
    CommandSerial, CommandSerialFactory, DummyOwnership,
    RecordingAcquisitionControl, _gateway_config_files,
    _gateway_status_rules, _http, _make_physical_service,
    _seed_energy_storage_mode, _seed_zero_schedule, _write_authorization,
)


def _seed_peak_thresholds(production, device_id, first, second, *, at=None):
    at = at or datetime.now(timezone.utc)
    values = {
        "peak_shaving_threshold_1_w": first,
        "peak_shaving_threshold_2_w": second,
    }
    words = [
        (int(first) >> 16) & 0xFFFF, int(first) & 0xFFFF,
        (int(second) >> 16) & 0xFFFF, int(second) & 0xFFFF,
    ]
    payload = {"fields": {
        "peak_shaving_max_import_power_w": {
            "parameter_id": "peak_shaving_max_import_power_w",
            "address": 0x1130, "raw_words": words[:2],
            "value": first, "unit": "W", "scale": 1, "data_type": "U32",
            "semantic_status": "documented_unverified"},
        "peak_shaving_max_export_power_w": {
            "parameter_id": "peak_shaving_max_export_power_w",
            "address": 0x1132, "raw_words": words[2:],
            "value": second, "unit": "W", "scale": 1, "data_type": "U32",
            "semantic_status": "documented_unverified"},
    }}
    store = Store(production)
    try:
        _add_aux(store, device_id, at, "tou_timed_peak", [
            ("peak_shaving_thresholds", 0x1130, 4, tuple(words),
             payload, "success"),
        ])
    finally:
        store.close()


class FakePeakClient:
    def __init__(self, first=500, second=600, *, mode="ok"):
        self.registers = {
            0x1130: [
                (int(first) >> 16) & 0xFFFF, int(first) & 0xFFFF,
                (int(second) >> 16) & 0xFFFF, int(second) & 0xFFFF],
            0x1110: [0],
        }
        self.writes = []
        self.readbacks = 0
        self.mode = mode

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        assert (register_address, register_width) == (0x1130, 4)
        self.readbacks += 1
        return {
            "request_status": "success", "operation": "readback",
            "register_address": 0x1130, "quantity": 4,
            "raw_words": list(self.registers[0x1130]),
            "physical_transmission": False,
        }

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        from ari_sofar.command.unbalanced_support import (
            PhysicalCommandTransportError,
        )
        assert (register_address, register_width) == (0x1130, 4)
        words = list(words)
        self.writes.append((0x1130, words))
        if self.mode == "timeout_after_send":
            # Simulate executed-but-unacknowledged write.
            self.registers[0x1130] = words
            raise PhysicalCommandTransportError(
                "simulated timeout", category="network_timeout",
                physical_transmission=True, outcome_unknown=True,
                write_acknowledged=False)
        if self.mode == "readback_mismatch":
            wrong = [words[0], words[1], 0, 999]
            self.registers[0x1130] = wrong
            return {
                **self._success_envelope(words, request_id),
                "readback_raw_words": wrong, "readback_match": False,
                "outcome": "write_acknowledged_readback_mismatch",
            }
        self.registers[0x1130] = list(words)
        return self._success_envelope(words, request_id)

    @staticmethod
    def _success_envelope(words, request_id):
        return {
            "request_status": "success", "operation": "write",
            "request_id": request_id, "gateway_session_id": "fake",
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "channel": "inverter_1",
            "slave_id": 1, "register_address": 0x1130, "quantity": 4,
            "function_code": 16, "words": list(words),
            "write_acknowledged": True, "applied": True,
            "physical_transmission": True, "serial_transmission": True,
            "readback_address": 0x1130, "readback_quantity": 4,
            "readback_raw_words": list(words), "readback_match": True,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


def _gateway_probe_with_peak(bounds=((100, 1000), (100, 1000))):
    def probe(device):
        base = _gateway_status_rules(device, feed_in=False,
                                     remote_on_off=False)
        base["status"]["command"]["rules"].append({
            "register_address": 0x1130, "width": 4, "function_code": 16,
            "kind": "peak_shaving_thresholds", "allowed_values": [],
            "field_bounds": {
                "peak_shaving_threshold_1_w": list(bounds[0]),
                "peak_shaving_threshold_2_w": list(bounds[1]),
            },
        })
        return base
    return probe


def _peak_authorization(tmp_path, *, first=(100, 1000),
                        second=(100, 1000), max_commands=4,
                        auth_id="peak-auth"):
    path = _write_authorization(
        tmp_path, authorization_id=auth_id,
        allowed_commands=[{
            "kind": "peak_shaving_thresholds",
            "register_address": 0x1130, "width": 4, "function_code": 16,
            "field_bounds": {
                "peak_shaving_threshold_1_w": list(first),
                "peak_shaving_threshold_2_w": list(second),
            },
        }])
    data = json.loads(path.read_text())
    data["max_commands"] = int(max_commands)
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


def _service(tmp_path, *, first=500, second=600, gate=True,
             bounds=((100, 1000), (100, 1000)), auth=None, fake=None):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_peak_thresholds(production, home.id, first, second)
    auth_path = auth or _peak_authorization(tmp_path, first=bounds[0],
                                            second=bounds[1])
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = _gateway_probe_with_peak(bounds)
    manager.physical_authorization_path = auth_path
    fake_client = fake or FakePeakClient(first=first, second=second)
    manager.physical_client_factory = lambda authorization: fake_client
    manager.physical_post_write_wait_s = 0.0
    manager.physical_apply_recovery_wait_s = 0.0
    manager.allow_peak_shaving_threshold_writes = bool(gate)
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    return app, home, production, manager, fake_client, auth_path


def _peak_b_authorization(tmp_path, *, auth_id="peak-b-auth"):
    path = _write_authorization(
        tmp_path, authorization_id=auth_id,
        allowed_commands=[
            {"kind": "peak_shaving_thresholds",
             "register_address": 0x1130, "width": 4, "function_code": 16,
             "field_bounds": {
                 "peak_shaving_threshold_1_w": [100, 1000],
                 "peak_shaving_threshold_2_w": [100, 1000]}},
            {"kind": "operating_mode",
             "register_address": 0x1110, "width": 1, "function_code": 16,
             "allowed_values": [0, 3]},
        ])
    data = json.loads(path.read_text())
    data["max_commands"] = 6
    data["max_session_duration_s"] = 600
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


def _enable_peak_class_b(manager, reference="ARI-DEC-PEAK-20261222"):
    from dataclasses import replace
    settings = manager.runtime.settings
    devices = []
    for device in settings.devices:
        if device.id == "inverter_home":
            device = replace(
                device,
                control_peak_shaving_persistent_configuration_accepted=True,
                control_peak_shaving_decision_reference=reference)
        devices.append(device)
    manager.runtime.settings = replace(settings, devices=tuple(devices))


class FakePeakModeClient(FakePeakClient):
    def __init__(self, first=0, second=0):
        super().__init__(first=first, second=second)
        self.registers[0x1110] = [0]

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        if (register_address, register_width) == (0x1110, 1):
            self.readbacks += 1
            return {
                "request_status": "success", "operation": "readback",
                "register_address": 0x1110, "quantity": 1,
                "raw_words": list(self.registers[0x1110]),
                "physical_transmission": False,
            }
        return super().readback(
            register_address=register_address, register_width=register_width,
            request_id=request_id, **kwargs)

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        if (register_address, register_width) == (0x1110, 1):
            words = list(words)
            self.writes.append((0x1110, words))
            self.registers[0x1110] = list(words)
            return {
                "request_status": "success", "operation": "write",
                "request_id": request_id, "gateway_session_id": "fake",
                "device_id": "inverter_home", "firmware": "V120005",
                "protocol_version": "01.36", "channel": "inverter_1",
                "slave_id": 1, "register_address": 0x1110, "quantity": 1,
                "function_code": 16, "words": words,
                "write_acknowledged": True, "applied": True,
                "physical_transmission": True, "serial_transmission": True,
                "readback_address": 0x1110, "readback_quantity": 1,
                "readback_raw_words": list(words), "readback_match": True,
                "outcome": "write_acknowledged_readback_verified",
                "outcome_unknown": False,
            }
        return super().write_words(
            words, register_address=register_address,
            register_width=register_width, nonce=nonce, request_id=request_id)


def test_peak_shaving_gateway_config_and_device_acceptance_validation(tmp_path):
    rule = {
        "register_address": 0x1130, "width": 4, "function_code": 16,
        "field_bounds": {
            "peak_shaving_threshold_1_w": [100, 1000],
            "peak_shaving_threshold_2_w": [100, 1000]}}
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=[rule])
    config = load_gateway_config(config_path)
    gateway_rule = config.command.rule_for(0x1130, 4)
    assert gateway_rule is not None
    assert gateway_rule.kind == "peak_shaving_thresholds"
    assert gateway_rule.validate_words([0, 100, 0, 1000]) is True
    assert gateway_rule.validate_words([0, 99, 0, 1000]) is False
    assert gateway_rule.validate_words([0, 100, 0, 1001]) is False
    assert gateway_rule.validate_words([0, 100, 0]) is False
    public = gateway_rule.to_public_dict()
    assert public["fields"] == [
        "peak_shaving_threshold_1_w", "peak_shaving_threshold_2_w"]
    assert public["field_bounds"] == rule["field_bounds"]
    assert public["word_order"] == "high_word_first_u32_pair"
    assert public["manufacturer_safe_range_w"] == [100, 65535]
    import uuid
    for bad_rule in (
            {**rule, "width": 2},
            {**rule, "register_address": 0x1132},
            {**rule, "field_bounds": {
                "peak_shaving_threshold_1_w": [0, 1000],
                "peak_shaving_threshold_2_w": [100, 1000]}},
            {**rule, "field_bounds": {
                "peak_shaving_threshold_1_w": [100, 70000],
                "peak_shaving_threshold_2_w": [100, 1000]}},
            {**rule, "field_bounds": {
                "peak_shaving_threshold_1_w": [100, 1000]}},
            {**rule, "allowed_values": [100, 200]}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(bad_dir, rules=[bad_rule])
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)

    # Gateway endpoint accepts the exact block and rejects out-of-bounds values.
    from ari_sofar.gateway.server import create_gateway_app
    from ari_sofar.gateway.protocol import PROTOCOL_VERSION, WRITE_ENDPOINT
    import threading
    import time
    fake_serial = CommandSerial()
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": CommandSerialFactory(fake_serial)})
    loop = asyncio.new_event_loop()
    ready = {}

    def run_server():
        asyncio.set_event_loop(loop)

        async def start():
            runner = TestServer(app)
            await runner.start_server()
            ready["port"] = runner.port
            ready["runner"] = runner
        loop.run_until_complete(start())
        loop.run_forever()

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1130, "quantity": 4, "function_code": 16,
    }
    try:
        status, envelope = _http(
            ready["port"], "POST", WRITE_ENDPOINT, token="write-token",
            body={**base, "request_id": "peak-w-1", "nonce": "peak-n-1",
                  "words": [0, 300, 0, 400]})
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["readback_match"] is True
        status, envelope = _http(
            ready["port"], "POST", WRITE_ENDPOINT, token="write-token",
            body={**base, "request_id": "peak-w-2", "nonce": "peak-n-2",
                  "words": [0, 99, 0, 400]})
        assert envelope["request_status"] == "failure"
        assert envelope["error_category"] == "value_not_allowed"
        assert "Peak Shaving thresholds" in envelope["error_message"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()

    # Per-device acceptance requires reference, control and commissioned command.
    base_config = '''
database = "db.sqlite"
catalogue = "registers/sofar_hyd_g3.toml"

[[devices]]
id = "inverter_home"
name = "ARI"
transport = "solarman_v5"
address = "SET_LOCALLY"
enabled = false
firmware = "V120005"
protocol_version = "01.36"
control_enabled = true
control_commissioned_commands = ["operating_mode", "peak_shaving_thresholds"]

[devices.control]
peak_shaving_persistent_configuration_accepted = true
peak_shaving_decision_reference = "ARI-DEC-PEAK-20261222"
'''
    config_file = tmp_path / "acceptance.toml"
    config_file.write_text(base_config)
    settings = load_settings(config_file)
    device = next(item for item in settings.devices
                  if item.id == "inverter_home")
    assert device.control_peak_shaving_persistent_configuration_accepted is True
    assert device.control_peak_shaving_decision_reference == (
        "ARI-DEC-PEAK-20261222")
    for bad_text in (
            base_config.replace(
                'control_commissioned_commands = ["operating_mode", "peak_shaving_thresholds"]',
                'control_commissioned_commands = ["operating_mode"]'),
            base_config.replace('control_enabled = true', 'control_enabled = false'),
            base_config.replace(
                'peak_shaving_decision_reference = "ARI-DEC-PEAK-20261222"',
                'peak_shaving_decision_reference = "   "')):
        bad_file = tmp_path / "bad-acceptance.toml"
        bad_file.write_text(bad_text)
        bad_settings = load_settings(bad_file)
        assert not any(item.id == "inverter_home"
                       for item in bad_settings.devices)
        assert any(item[0] == "inverter_home"
                   for item in bad_settings.invalid_devices)


def test_peak_shaving_codec_scope_plan_and_virtual_bench():
    # Exact high-word-first four-word atomic block.
    values = {"peak_shaving_threshold_1_w": 100,
              "peak_shaving_threshold_2_w": 65535}
    assert encode_peak_shaving_block(values) == [0, 100, 0, 65535]
    assert decode_peak_shaving_block([0, 100, 0, 65535]) == values
    # Observed zero is decodable/evidence-preserved but not writable.
    assert decode_peak_shaving_block([0, 0, 0, 0]) == {
        "peak_shaving_threshold_1_w": 0,
        "peak_shaving_threshold_2_w": 0}
    assert validate_peak_shaving_values(values) == (True, None)
    for bad in (
            {"peak_shaving_threshold_1_w": 0,
             "peak_shaving_threshold_2_w": 100},
            {"peak_shaving_threshold_1_w": 99,
             "peak_shaving_threshold_2_w": 100},
            {"peak_shaving_threshold_1_w": 100,
             "peak_shaving_threshold_2_w": 65536},
            {"peak_shaving_threshold_1_w": 100,
             "peak_shaving_threshold_2_w": 655000},
            {"peak_shaving_threshold_1_w": True,
             "peak_shaving_threshold_2_w": 100},
            {"peak_shaving_threshold_1_w": 100}):
        ok, reason = validate_peak_shaving_values(bad)
        assert ok is False
        with pytest.raises(PhysicalCommandError):
            encode_peak_shaving_block(bad)

    scope_raw = {
        "kind": "peak_shaving_thresholds", "register_address": 0x1130,
        "width": 4, "function_code": 16,
        "field_bounds": {
            "peak_shaving_threshold_1_w": [100, 1000],
            "peak_shaving_threshold_2_w": [100, 1000]},
    }
    scope = parse_physical_command_scope(scope_raw)
    assert scope.kind == "peak_shaving_thresholds"
    assert scope.validate_words([0, 100, 0, 1000]) is True
    assert scope.validate_words([0, 99, 0, 1000]) is False
    assert scope.validate_words([0, 100, 0]) is False  # not four words
    assert scope.validate_words([0, 100, 0, 1001]) is False
    # Partial individual 0x1130/2 or 0x1132/2 block is not representable.
    for bad in (
            {**scope_raw, "width": 2},
            {**scope_raw, "register_address": 0x1132},
            {**scope_raw, "field_bounds": {
                "peak_shaving_threshold_1_w": [0, 1000],
                "peak_shaving_threshold_2_w": [100, 1000]}},
            {**scope_raw, "field_bounds": {
                "peak_shaving_threshold_1_w": [100, 65536],
                "peak_shaving_threshold_2_w": [100, 1000]}},
            {**scope_raw, "field_bounds": {
                "peak_shaving_threshold_1_w": [100, 1000]}},
            {**scope_raw, "allowed_values": [100, 200]}):
        with pytest.raises(PhysicalCommandError):
            parse_physical_command_scope(bad)

    # Plan keeps manufacturer-safe range and reports C for observed 0/0.
    plan = build_peak_shaving_thresholds_plan(
        "inverter_home", "V120005",
        proposed={"peak_shaving_threshold_1_w": 500,
                  "peak_shaving_threshold_2_w": 600},
        current={"peak_shaving_threshold_1_w": 0,
                 "peak_shaving_threshold_2_w": 0})
    assert plan["command_type"] == PEAK_SHAVING_COMMAND_TYPE
    assert plan["register_address"] == PEAK_SHAVING_ADDRESS
    assert plan["register_width"] == 4
    assert plan["raw_encoded_words"] == [0, 500, 0, 600]
    assert plan["write_group"]["manufacturer_safe_range_w"] == [100, 65535]
    assert plan["restoration_action"]["exact_restoration_established"] is False
    assert plan["restoration_action"]["restoration_classification"].startswith("C")
    good_plan = build_peak_shaving_thresholds_plan(
        "inverter_home", "V120005",
        proposed={"peak_shaving_threshold_1_w": 510,
                  "peak_shaving_threshold_2_w": 610},
        current={"peak_shaving_threshold_1_w": 500,
                 "peak_shaving_threshold_2_w": 600})
    assert good_plan["restoration_action"]["exact_restoration_established"] is True
    assert good_plan["restoration_action"]["restoration_classification"].startswith("A")
    assert good_plan["restoration_action"]["restore_raw_words"] == [0, 500, 0, 600]

    # Virtual bench: exact four-word atomic write/readback and firmware range.
    bank = SimulatedRegisterBank(peak_shaving_profile="V120005")
    accepted = bank.apply_bench_write(address=0x1130,
                                      words=[0, 100, 0, 1024])
    assert accepted["applied"] is True
    assert bank.read_words(0x1130, 4) == [0, 100, 0, 1024]
    with pytest.raises(ValueError):
        bank._stage_write(0x1130, [0, 99, 0, 1024])  # V120 <100 W
    with pytest.raises(ValueError):
        bank._stage_write(0x1130, [0, 100, 0])  # partial block
    v112 = SimulatedRegisterBank(peak_shaving_profile="V112351")
    assert v112.apply_bench_write(address=0x1130,
                                  words=[0, 0, 0, 1024])["applied"] is True
    with pytest.raises(ValueError):
        v112._stage_write(0x1130, [0, 100000, 0, 1024])  # >655000 internal
    assert 0x1134 not in v112.registers and 0x1135 not in v112.registers


def test_peak_shaving_viewer_gate_and_restoration_class_for_observed_zero(tmp_path):
    app, home, production, manager, fake, _auth = _service(
        tmp_path, first=0, second=0, gate=False)
    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            modes = next(item for item in state["parameters"]
                         if item["key"] == "energy_storage_mode")
            assert [c["value"] for c in modes["choices"]] == [0, 3, 4]
            assert [o["value"] for o in state["manual_research"][
                "mode_control"]["options"]] == [0, 3, 4]
            peak = state["peak_shaving_control"]
            assert peak["register_address"] == 0x1130
            assert peak["width"] == 4
            assert peak["actual"] == {
                "peak_shaving_threshold_1_w": 0,
                "peak_shaving_threshold_2_w": 0,
            }
            assert peak["bounds"] == {
                "peak_shaving_threshold_1_w": [100, 1000],
                "peak_shaving_threshold_2_w": [100, 1000],
            }
            assert peak["visible_min_w"] == 100
            assert peak["visible_max_w"] == 65535
            assert "direction reconciled" in peak["direction_sign_note"].lower()
            assert "import" in peak["direction_sign_note"].lower()
            assert "export" in peak["direction_sign_note"].lower()
            assert "2021" in peak["direction_sign_note"]
            assert "V1.41/V1.43" in peak["direction_sign_note"]
            assert [field["short_label"] for field in peak["fields"]] == [
                "Import limit (buy)", "Export limit (sell)"]
            assert "NVM" in peak["persistence_note"]
            assert peak["restoration"]["classification"].startswith("C")
            assert peak["restoration"]["exact_restoration_possible"] is False
            assert peak["physical_threshold_writes_available"] is False
            assert "pending" in peak["threshold_write_unavailable_reason"].lower()
            assert peak["available"] is True  # authorization present
            assert peak["status"] == "unavailable_pending_operator_decision"
            assert peak["software_implemented"] is True

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-zero"})).json()
            assert session["request_status"] == "success"
            # Atomic validation: both thresholds must be supplied/valid because
            # the observed other threshold 0 is not writable.
            one = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300}})).json()
            assert one["request_status"] == "failure"
            assert "atomic" in one["error_message"].lower()
            low = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 99,
                                 "peak_shaving_threshold_2_w": 300}})).json()
            assert low["request_status"] == "failure"
            high = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300,
                                 "peak_shaving_threshold_2_w": 65536}})).json()
            assert high["request_status"] == "failure"
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300,
                                 "peak_shaving_threshold_2_w": 400}})).json()
            assert proposed["request_status"] == "success", proposed
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            review = reviewed["review"]
            command = next(item for item in review["commands"]
                           if item["command_type"] == PEAK_SHAVING_COMMAND_TYPE)
            assert command["raw_encoded_words"] == [0, 300, 0, 400]
            assert command["register_width"] == 4
            assert review["executable"] is False
            assert review["physical_execution_available"] is False
            assert any("pending a separate documented operator decision" in reason
                       for reason in review["non_executable_reasons"])
            assert review["peak_shaving_gateway_capability"]["available"] is True
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            assert refused["physical_transmission"] is False
            assert fake.writes == []
            code_set = {item["code"] for item in refused.get("blockers", [])}
            assert "peak_shaving_threshold_writes_unavailable_pending_operator_decision" in code_set
            assert "peak_shaving_threshold_restoration_not_established" in code_set
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())


def test_peak_shaving_enabled_synthetic_apply_readback_restore_audit(tmp_path):
    app, home, production, manager, fake, auth_path = _service(
        tmp_path, first=500, second=600, gate=True)
    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            peak = state["peak_shaving_control"]
            assert peak["physical_threshold_writes_available"] is True
            assert peak["restoration"]["classification"].startswith("A")
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-apply"})).json()
            assert session["request_status"] == "success"
            audit_id = session["session"]["audit_session_id"]
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 510,
                                 "peak_shaving_threshold_2_w": 610}})).json()
            assert proposed["request_status"] == "success", proposed
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            command = reviewed["review"]["commands"][0]
            assert command["command_type"] == PEAK_SHAVING_COMMAND_TYPE
            assert command["raw_encoded_words"] == [0, 510, 0, 610]
            applied = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["match"] is True
            assert applied["readback"]["raw_words"] == [0, 510, 0, 610]
            assert applied["readback"]["decoded"] == {
                "peak_shaving_threshold_1_w": 510,
                "peak_shaving_threshold_2_w": 610}
            assert fake.writes == [(0x1130, [0, 510, 0, 610])]
            assert applied["current_verified_values"][
                "peak_shaving_threshold_1_w"] == 510
            evidence = read_persisted_control_evidence(production, home.id)
            assert evidence["configuration_readback"][
                "peak_shaving_threshold_1_w"]["value"] == 510
            assert evidence["configuration_readback"][
                "peak_shaving_threshold_2_w"]["value"] == 610
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "peak_shaving_thresholds"]
            assert fake.writes[-1] == (0x1130, [0, 500, 0, 600])
            assert restored["current_verified_values"][
                "peak_shaving_threshold_1_w"] == 500
            audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                events = audit.physical_events(audit_id)
                verification = [event["payload"] for event in events
                                if event["event_type"] ==
                                "physical_command_verification_recorded"]
                assert len(verification) == 2
                assert verification[0]["verification_record"][
                    "immediate_readback"]["raw_words"] == [0, 510, 0, 610]
                completed = [event["payload"] for event in events
                             if event["event_type"] ==
                             "physical_restoration_sequence_completed"]
                assert completed and completed[0]["restoration_verified"] is True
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


def test_peak_shaving_class_b_accepted_device_persistent_apply_mode_restore_audit(tmp_path):
    auth_path = _peak_b_authorization(tmp_path)
    fake = FakePeakModeClient(first=0, second=0)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=0, second=0, gate=False, auth=auth_path, fake=fake)
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            peak = state["peak_shaving_control"]
            assert peak["physical_threshold_writes_available"] is True
            assert peak["persistent_configuration_accepted"] is True
            assert peak["persistent_configuration_decision_reference"] == (
                "ARI-DEC-PEAK-20261222")
            assert peak["restoration"]["classification"].startswith("B")
            assert peak["restoration"]["mode_only_restore"] is True
            assert peak["restoration"]["retains_configured_thresholds"] is True
            assert peak["restoration"]["threshold_restore_exact"] is False
            assert peak["persistent_thresholds_retained_on_restore"] is True
            assert "accepts persistent Peak Shaving" in peak["restoration"][
                "note"]

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-b"})).json()
            assert session["request_status"] == "success", session
            audit_id = session["session"]["audit_session_id"]
            assert session["session"]["peak_restoration_classification"].startswith("B")
            assert session["session"]["peak_shaving_persistent_configuration_accepted"] is True

            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300,
                                 "peak_shaving_threshold_2_w": 400}})).json()
            assert proposed["request_status"] == "success", proposed
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            command = next(item for item in reviewed["review"]["commands"]
                           if item["command_type"] == PEAK_SHAVING_COMMAND_TYPE)
            assert command["raw_encoded_words"] == [0, 300, 0, 400]
            assert command.get("restoration_action", {}).get(
                "restoration_classification", "").startswith("B_")
            assert "peak_shaving_class_b_restore_original_mode_retain_persistent_thresholds" in command.get(
                "restrictions", [])
            applied = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["raw_words"] == [0, 300, 0, 400]
            assert fake.writes == [(0x1130, [0, 300, 0, 400])]

            # Enter allowed Passive mode 3 after thresholds are configured.
            mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert mode["request_status"] == "success", mode
            mode_review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert mode_review["review"]["executable"] is True, mode_review
            mode_applied = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert mode_applied["request_status"] == "success", mode_applied
            assert mode_applied["readback"]["raw_words"] == [3]
            assert fake.writes[-1] == (0x1110, [3])

            # Classification B restore: original mode 0 only, no threshold write.
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "operating_mode"]
            assert restored["persistent_thresholds_retained"] is True
            assert restored["retained_threshold_values"] == {
                "peak_shaving_threshold_1_w": 300,
                "peak_shaving_threshold_2_w": 400}
            assert restored["original_threshold_values"] == {
                "peak_shaving_threshold_1_w": 0,
                "peak_shaving_threshold_2_w": 0}
            assert fake.writes[-1] == (0x1110, [0])
            assert not any(address == 0x1130 for address, _ in fake.writes[1:])
            assert len([item for item in fake.writes if item[0] == 0x1130]) == 1
            assert restored["current_verified_values"][
                "peak_shaving_threshold_1_w"] == 300

            audit = ControlAuditStore(
                tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                events = audit.physical_events(audit_id)
                retained_events = [
                    event["payload"] for event in events
                    if event["event_type"] ==
                    "persistent_peak_shaving_thresholds_retained"]
                assert retained_events
                payload = retained_events[-1]
                assert payload["persistent_configuration_accepted"] is True
                assert payload["decision_reference"] == "ARI-DEC-PEAK-20261222"
                assert payload["threshold_restoration_performed"] is False
                assert payload["original_thresholds"] == {
                    "peak_shaving_threshold_1_w": 0,
                    "peak_shaving_threshold_2_w": 0}
                assert payload["retained_thresholds"] == {
                    "peak_shaving_threshold_1_w": 300,
                    "peak_shaving_threshold_2_w": 400}
            finally:
                audit.close()
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_peak_shaving_zero_original_mode_order_and_uncertain_write_recovery(tmp_path):
    # 1) Observed 0/0 cannot be restored even with the test-only gate enabled.
    app, home, production, manager, fake, _auth = _service(
        tmp_path, first=0, second=0, gate=True)
    async def run_zero():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-zero-gate"})).json()
            assert session["request_status"] == "success"
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300,
                                 "peak_shaving_threshold_2_w": 400}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is False
            assert any("outside manufacturer-safe" in reason.lower()
                       for reason in reviewed["review"]["non_executable_reasons"])
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            codes = {item["code"] for item in refused.get("blockers", [])}
            assert "peak_shaving_threshold_restoration_not_established" in codes
            assert fake.writes == []
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_zero())

    # 2) Mode 3 (Passive) blocked by mode/threshold ordering.
    (tmp_path / "mode3").mkdir(exist_ok=True)
    (tmp_path / "mode3").mkdir(exist_ok=True)
    (tmp_path / "mode3").mkdir(exist_ok=True)
    app2, home2, production2, manager2, fake2, _auth2 = _service(
        tmp_path / "mode3", first=500, second=600, gate=True)
    _seed_energy_storage_mode(production2, home2.id, 3)
    async def run_mode3():
        client = TestClient(TestServer(app2))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-mode3"})).json()
            assert session["request_status"] == "success"
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 510,
                                 "peak_shaving_threshold_2_w": 610}})
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/review", json={})
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            codes = {item["code"] for item in refused.get("blockers", [])}
            assert "peak_shaving_thresholds_require_self_use_mode_order" in codes
            assert fake2.writes == []
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_mode3())

    # 3) Readback mismatch records uncertain write; restore reconciles and
    # restores exact captured original without any automatic retry on apply.
    fake_mismatch = FakePeakClient(500, 600, mode="readback_mismatch")
    (tmp_path / "mismatch").mkdir(exist_ok=True)
    (tmp_path / "mismatch").mkdir(exist_ok=True)
    (tmp_path / "mismatch").mkdir(exist_ok=True)
    app3, home3, production3, manager3, _, _auth3 = _service(
        tmp_path / "mismatch", first=500, second=600, gate=True,
        fake=fake_mismatch)
    async def run_mismatch():
        client = TestClient(TestServer(app3))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-mismatch"})).json()
            assert session["request_status"] == "success"
            await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 510,
                                 "peak_shaving_threshold_2_w": 610}})
            await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/review", json={})
            applied = await (await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "failure"
            assert applied["error_category"] == "readback_mismatch"
            assert applied["no_automatic_retry"] is True
            assert len(fake_mismatch.writes) == 1
            state = await (await client.get(
                f"/api/v1/ems/devices/{home3.id}/control")).json()
            assert state["session"]["uncertain_physical_writes"]
            assert state["manual_research"]["command_permission"]["apply"][
                "blocker_code"] == "uncertain_physical_write_requires_reconciliation"
            # Restore performs a fresh read-only readback, updates observed
            # state to the mismatched values, then writes exact original.
            fake_mismatch.mode = "ok"
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert restored["uncertain_write_reconciliation"][
                "attempted"] is True
            assert restored["uncertain_write_reconciliation"][
                "entries"][0]["decoded"] == {
                    "peak_shaving_threshold_1_w": 510,
                    "peak_shaving_threshold_2_w": 999}
            assert fake_mismatch.writes[-1] == (0x1130, [0, 500, 0, 600])
            await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_mismatch())

    # 4) Communication timeout leaves an uncertain write; no retry; expired
    # authorization fails closed before any write.
    fake_timeout = FakePeakClient(500, 600, mode="timeout_after_send")
    (tmp_path / "timeout").mkdir(exist_ok=True)
    (tmp_path / "timeout").mkdir(exist_ok=True)
    (tmp_path / "timeout").mkdir(exist_ok=True)
    app4, home4, production4, manager4, _, auth4 = _service(
        tmp_path / "timeout", first=500, second=600, gate=True,
        fake=fake_timeout)
    async def run_timeout_auth():
        client = TestClient(TestServer(app4))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home4.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-timeout"})).json()
            assert session["request_status"] == "success"
            await client.post(
                f"/api/v1/ems/devices/{home4.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 510,
                                 "peak_shaving_threshold_2_w": 610}})
            await client.post(
                f"/api/v1/ems/devices/{home4.id}/control/review", json={})
            applied = await (await client.post(
                f"/api/v1/ems/devices/{home4.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "failure"
            assert applied["outcome_unknown"] is True
            assert applied["no_automatic_retry"] is True
            assert len(fake_timeout.writes) == 1
            # Expire authorization; restore must refuse and not retry write.
            data = json.loads(auth4.read_text())
            data["issued_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            data["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            auth4.write_text(json.dumps(data))
            auth4.chmod(0o600)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home4.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "failure"
            assert restored["executed"] is False
            assert len(fake_timeout.writes) == 1
            await client.post(
                f"/api/v1/ems/devices/{home4.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_timeout_auth())


def test_peak_shaving_preflight_protections_mode_order_and_budget(tmp_path):
    from dataclasses import replace
    from ari_sofar.command.unbalanced_support import (
        evaluate_peak_shaving_thresholds_preflight,
        load_physical_command_authorization,
    )
    app, home, production, manager, fake, auth_path = _service(
        tmp_path, first=500, second=600, gate=True)
    authorization = load_physical_command_authorization(auth_path)
    evidence = read_persisted_control_evidence(production, home.id)
    frame = manager._fresh_frame_for_physical(home)
    base = dict(
        frame=frame, evidence=evidence, device_id=home.id,
        firmware="V120005", protocol_version="01.36",
        gateway_channel="inverter_1", authorization=authorization,
        original_value={"peak_shaving_threshold_1_w": 500,
                        "peak_shaving_threshold_2_w": 600},
        proposed_value={"peak_shaving_threshold_1_w": 510,
                        "peak_shaving_threshold_2_w": 610},
        current_value={"peak_shaving_threshold_1_w": 500,
                       "peak_shaving_threshold_2_w": 600},
        changes={
            "peak_shaving_threshold_1_w": {"original": 500, "proposed": 510},
            "peak_shaving_threshold_2_w": {"original": 600, "proposed": 610},
        },
        action="apply", physical_threshold_writes_enabled=True)
    ready = evaluate_peak_shaving_thresholds_preflight(**base)
    assert ready["ready"] is True, ready
    assert ready["mode_threshold_ordering"][
        "threshold_write_while_mode4_allowed"] is False

    # Default gate keeps writes unavailable even with all other inputs ready.
    gated = evaluate_peak_shaving_thresholds_preflight(
        **{**base, "physical_threshold_writes_enabled": False})
    assert gated["ready"] is False
    assert "peak_shaving_threshold_writes_unavailable_pending_operator_decision" in gated[
        "blocker_codes"]
    # Observed zero original is not restorable.
    zero_original = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "original_value": {"peak_shaving_threshold_1_w": 0,
                           "peak_shaving_threshold_2_w": 0}})
    assert "peak_shaving_threshold_restoration_not_established" in zero_original[
        "blocker_codes"]

    # Active/unknown fault blocks.
    fault_measurement = frame.measurements["fault_indicators"]
    fault_value = dict(fault_measurement.value)
    fault_value["active"] = [{
        "fault_number": 1, "address": 0x0405, "bit": 0,
        "name": "GridOVP", "interpreted": True}]
    frame.measurements["fault_indicators"] = replace(
        fault_measurement, value=fault_value, quality="valid")
    fault_blocked = evaluate_peak_shaving_thresholds_preflight(**base)
    assert "confirmed_or_unknown_fault_active" in fault_blocked["blocker_codes"]
    fault_value["active"] = []
    frame.measurements["fault_indicators"] = replace(
        fault_measurement, value=fault_value, quality="valid")

    # BMS protection bit blocks.
    bms_measurement = frame.measurements["bms_alarm_raw"]
    bms_value = dict(bms_measurement.value)
    bms_value["protection_bits"] = [1]
    frame.measurements["bms_alarm_raw"] = replace(
        bms_measurement, value=bms_value, quality="valid")
    bms_blocked = evaluate_peak_shaving_thresholds_preflight(**base)
    assert "bms_protection_bits_active" in bms_blocked["blocker_codes"]
    frame.measurements["bms_alarm_raw"] = bms_measurement

    # Missing/stale required electrical measurement blocks.
    pcc_measurement = frame.measurements["pcc_active_power_total_w"]
    frame.measurements["pcc_active_power_total_w"] = replace(
        pcc_measurement, quality="missing")
    stale_blocked = evaluate_peak_shaving_thresholds_preflight(**base)
    assert "required_measurement_not_control_fresh" in stale_blocked[
        "blocker_codes"]
    frame.measurements["pcc_active_power_total_w"] = pcc_measurement

    # Mode 4 active (or Passive mode 3) blocks threshold write ordering.
    mode_measurement = frame.measurements["energy_management_mode"]
    for bad_mode in (3, 4):
        frame.measurements["energy_management_mode"] = replace(
            mode_measurement, value=bad_mode, quality="valid")
        mode_blocked = evaluate_peak_shaving_thresholds_preflight(**base)
        assert "peak_shaving_thresholds_require_self_use_mode_order" in mode_blocked[
            "blocker_codes"]
    frame.measurements["energy_management_mode"] = mode_measurement

    # Budget reservation: one authorized write cannot apply because the same
    # write must also be preserved for restoration.
    (tmp_path / "budget").mkdir(exist_ok=True)
    app_b, home_b, production_b, manager_b, fake_b, _auth_b = _service(
        tmp_path / "budget", first=500, second=600, gate=True,
        auth=_peak_authorization(tmp_path / "budget", first=(100, 1000),
                                 second=(100, 1000),
                                 max_commands=1, auth_id="peak-budget"))

    async def run_budget():
        client = TestClient(TestServer(app_b))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home_b.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-budget"})).json()
            assert session["request_status"] == "success"
            await client.post(
                f"/api/v1/ems/devices/{home_b.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 510,
                                 "peak_shaving_threshold_2_w": 610}})
            await client.post(
                f"/api/v1/ems/devices/{home_b.id}/control/review", json={})
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home_b.id}/control/apply",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            assert refused["status"] == "REFUSED_RESTORATION_BUDGET_RESERVED"
            assert fake_b.writes == []
            await client.post(
                f"/api/v1/ems/devices/{home_b.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_budget())
