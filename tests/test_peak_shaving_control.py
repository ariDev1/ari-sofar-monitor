"""Offline tests for declarative Peak Shaving (mode 4 + 0x1130/4) support.

No real device, gateway, serial port, service or database is touched.
Physical threshold writes remain unavailable by default; synthetic tests
explicitly enable the internal test-only flag to exercise the guarded
application/restoration path.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command.unbalanced_support import (
    PEAK_SHAVING_ADDRESS, PEAK_SHAVING_COMMAND_TYPE, PEAK_SHAVING_FIELDS,
    PhysicalCommandError, build_peak_shaving_thresholds_plan,
    build_physical_operating_mode_plan,
    decode_peak_shaving_block, encode_peak_shaving_block,
    evaluate_operating_mode_preflight,
    load_physical_command_authorization,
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


def _gateway_probe_with_peak(bounds=((100, 1000), (100, 1000)), *,
                             mode4=True):
    def probe(device):
        base = _gateway_status_rules(device, feed_in=False,
                                     remote_on_off=False)
        if mode4:
            for rule in base["status"]["command"]["rules"]:
                if rule.get("register_address") == 0x1110:
                    rule["allowed_values"] = [0, 3, 4]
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
             "allowed_values": [0, 3, 4]},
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
    def __init__(self, first=0, second=0, *, mode_fault=None):
        super().__init__(first=first, second=second)
        self.registers[0x1110] = [0]
        self.registers[0x1187] = [0] * 6
        self.mode_fault = mode_fault

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        if (register_address, register_width) in ((0x1110, 1), (0x1187, 6)):
            self.readbacks += 1
            return {
                "request_status": "success", "operation": "readback",
                "register_address": register_address,
                "quantity": register_width,
                "raw_words": list(self.registers[register_address]),
                "physical_transmission": False,
            }
        return super().readback(
            register_address=register_address, register_width=register_width,
            request_id=request_id, **kwargs)

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        if (register_address, register_width) == (0x1187, 6):
            words = list(words)
            self.writes.append((0x1187, words))
            self.registers[0x1187] = words
            return {
                "request_status": "success", "operation": "write",
                "request_id": request_id, "gateway_session_id": "fake",
                "device_id": "inverter_home", "firmware": "V120005",
                "protocol_version": "01.36", "channel": "inverter_1",
                "slave_id": 1, "register_address": 0x1187, "quantity": 6,
                "function_code": 16, "words": words,
                "write_acknowledged": True, "applied": True,
                "physical_transmission": True, "serial_transmission": True,
                "readback_address": 0x1187, "readback_quantity": 6,
                "readback_raw_words": words, "readback_match": True,
                "outcome": "write_acknowledged_readback_verified",
                "outcome_unknown": False,
            }
        if (register_address, register_width) == (0x1110, 1):
            words = list(words)
            self.writes.append((0x1110, words))
            self.registers[0x1110] = list(words)
            if self.mode_fault == "timeout_after_send":
                from ari_sofar.command.unbalanced_support import (
                    PhysicalCommandTransportError,
                )
                raise PhysicalCommandTransportError(
                    "simulated mode write timeout", category="network_timeout",
                    physical_transmission=True, outcome_unknown=True,
                    write_acknowledged=False)
            readback_words = list(words)
            readback_match = True
            if self.mode_fault == "readback_mismatch":
                readback_words = [0]
                readback_match = False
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
                "readback_raw_words": readback_words,
                "readback_match": readback_match,
                "outcome": ("write_acknowledged_readback_verified"
                            if readback_match else
                            "write_acknowledged_readback_mismatch"),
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
    from ari_sofar.gateway.protocol import (
        COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, PROTOCOL_VERSION, WRITE_ENDPOINT,
    )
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
    status, owned = _http(
        ready["port"], "POST", COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
        token="write-token",
        body={"protocol": PROTOCOL_VERSION, "request_id": "peak-own-1",
              "device_id": "inverter_home", "firmware": "V120005",
              "protocol_version": "01.36", "channel": "inverter_1",
              "slave_id": 1, "mode": "manual_control",
              "owner_id": "peak-test-owner", "ttl_s": 120.0})
    assert status == 200
    lease = owned["ownership"]
    base["ownership"] = {"lease_id": lease["lease_id"],
                         "owner_id": lease["owner_id"],
                         "mode": lease["mode"]}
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
            refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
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
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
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
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["raw_words"] == [0, 300, 0, 400]
            assert fake.writes == [(0x1130, [0, 300, 0, 400])]

            # Enter Peak Shaving mode 4 after thresholds are configured.
            mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 4}})).json()
            assert mode["request_status"] == "success", mode
            mode_review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert mode_review["review"]["executable"] is True, mode_review
            mode_command = mode_review["review"]["commands"][0]
            assert mode_command["command_type"] == "prepare_operating_mode_transition"
            assert mode_command["raw_encoded_words"] == [4]
            mode_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert mode_applied["request_status"] == "success", mode_applied
            assert mode_applied["readback"]["raw_words"] == [4]
            assert mode_applied["readback"]["value"] == 4
            assert mode_applied["readback"]["match"] is True
            assert mode_applied["preflight"]["command_scope"] == (
                "0x1110/1 FC16 values {0,3,4}")
            assert mode_applied["verified_operating_mode_before"] == 0
            assert mode_applied["verified_operating_mode_after"] == 4
            assert fake.writes[-1] == (0x1110, [4])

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


def test_peak_shaving_mode4_device_specific_preflight_plan_and_scope_restrictions(
        tmp_path):
    auth_path = _peak_b_authorization(tmp_path)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=300, second=400, gate=False, auth=auth_path,
        fake=FakePeakModeClient(300, 400))
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")
    frame = manager._fresh_frame_for_physical(home)
    evidence = read_persisted_control_evidence(production, home.id)
    authorization = load_physical_command_authorization(auth_path)
    base = dict(
        frame=frame, evidence=evidence, device_id=home.id,
        firmware="V120005", protocol_version="01.36",
        gateway_channel="inverter_1", authorization=authorization,
        original_value=0, proposed_value=4, current_value=0,
        changes={"energy_storage_mode": {"original": 0, "proposed": 4}},
        action="apply", allowed_mode_values=(0, 3, 4))
    ready = evaluate_operating_mode_preflight(**base)
    assert ready["ready"] is True, ready
    assert ready["command_scope"] == "0x1110/1 FC16 values {0,3,4}"
    assert ready["state_tracking"]["peak_shaving_mode_4_enabled"] is True
    assert any(item["code"] == "peak_shaving_mode_4_runtime_and_ordering_note"
               for item in ready["warnings"])

    # Default/uncommissioned preflight remains restricted to {0,3}.
    uncommissioned = evaluate_operating_mode_preflight(**{
        **base, "allowed_mode_values": None})
    assert uncommissioned["ready"] is False
    codes = set(uncommissioned["blocker_codes"])
    assert "operating_mode_value_not_allowed" in codes
    assert "operating_mode_peak_shaving_4_not_supported_for_device" in codes
    assert uncommissioned["command_scope"] == "0x1110/1 FC16 values {0,3}"

    # Unreviewed identity is refused even if a caller passes {0,3,4}.
    unknown_scope_block = evaluate_operating_mode_preflight(**{
        **base, "device_id": "inverter_other", "firmware": "V120005",
        "protocol_version": "01.36"})
    assert "operating_mode_peak_shaving_4_not_supported_for_device" in \
        unknown_scope_block["blocker_codes"]

    # Legacy auth [0,3] cannot authorize mode 4.
    legacy_auth_path = tmp_path / "legacy-mode-auth.json"
    auth_data = json.loads(auth_path.read_text())
    for item in auth_data["allowed_commands"]:
        if item["kind"] == "operating_mode":
            item["allowed_values"] = [0, 3]
    legacy_auth_path.write_text(json.dumps(auth_data))
    legacy_auth_path.chmod(0o600)
    legacy_auth = load_physical_command_authorization(legacy_auth_path)
    legacy_result = evaluate_operating_mode_preflight(**{
        **base, "authorization": legacy_auth})
    assert legacy_result["ready"] is False
    assert "physical_authorization_scope_mismatch" in legacy_result[
        "blocker_codes"]

    # Mode 4 before thresholds are configured is refused.
    (tmp_path / "zero-threshold-mode4").mkdir()
    app0, home0, production0, manager0, _, auth0 = _service(
        tmp_path / "zero-threshold-mode4", first=0, second=0, gate=False,
        auth=_peak_b_authorization(tmp_path, auth_id="peak-b-zero"),
        fake=FakePeakModeClient(0, 0))
    # _service writes auth into the shared tmp root; use its actual path.
    _enable_peak_class_b(manager0, "ARI-DEC-PEAK-20261222")
    frame0 = manager0._fresh_frame_for_physical(home0)
    evidence0 = read_persisted_control_evidence(production0, home0.id)
    zero_result = evaluate_operating_mode_preflight(**{
        **base,
        "frame": frame0, "evidence": evidence0, "device_id": home0.id,
        "authorization": load_physical_command_authorization(auth0)})
    assert zero_result["ready"] is False
    assert "peak_shaving_mode_4_requires_configured_thresholds" in         zero_result["blocker_codes"]

    # Plan builder is device-specific as well.
    plan = build_physical_operating_mode_plan(
        "inverter_home", "V120005", value=4, original_value=0,
        protocol_version="01.36", allowed_mode_values=(0, 3, 4))
    assert plan["raw_encoded_words"] == [4]
    assert "{0,3,4}" in plan["encoding"]
    with pytest.raises(PhysicalCommandError):
        build_physical_operating_mode_plan(
            "inverter_home", "V120005", value=4, original_value=0,
            protocol_version="01.36")
    lab_plan = build_physical_operating_mode_plan(
        "inverter_lab", "V112351", value=4, original_value=4,
        protocol_version="01.08", allowed_mode_values=(0, 3, 4))
    assert lab_plan["raw_encoded_words"] == [4]
    assert "{0,3,4}" in lab_plan["encoding"]
    with pytest.raises(PhysicalCommandError):
        build_physical_operating_mode_plan(
            "inverter_other", "V112351", value=4, original_value=4,
            protocol_version="01.08", allowed_mode_values=(0, 3, 4))
    with pytest.raises(PhysicalCommandError):
        build_physical_operating_mode_plan(
            "inverter_lab", "V112351", value=4, original_value=4,
            protocol_version="01.36", allowed_mode_values=(0, 3, 4))


def test_peak_shaving_mode4_failure_readback_mismatch_restore_retains_thresholds(
        tmp_path):
    auth_path = _peak_b_authorization(tmp_path)
    fake = FakePeakModeClient(first=0, second=0, mode_fault="readback_mismatch")
    app, home, production, manager, _, _ = _service(
        tmp_path, first=0, second=0, gate=False, auth=auth_path, fake=fake)
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-mode4-fail"})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300,
                                 "peak_shaving_threshold_2_w": 400}})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 4}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            failed = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert failed["request_status"] == "failure", failed
            assert failed["status"] == "PHYSICAL_READBACK_MISMATCH"
            assert failed["error_category"] == "readback_mismatch"
            assert failed["no_automatic_retry"] is True
            assert failed["readback"]["raw_words"] == [0]
            assert [item for item in fake.writes if item[0] == 0x1110] == [
                (0x1110, [4])]
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["session"]["uncertain_physical_writes"]
            assert state["session"]["current_verified_values"][
                "energy_storage_mode"] == 0

            # Restore reconciles the uncertain 0x1110 readback (actual 4) and
            # restores the captured original mode 0 only; thresholds persist.
            fake.mode_fault = None
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert restored["uncertain_write_reconciliation"][
                "entries"][0]["decoded"] == 4
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "operating_mode"]
            assert restored["persistent_thresholds_retained"] is True
            assert restored["current_verified_values"]["energy_storage_mode"] == 0
            assert restored["current_verified_values"][
                "peak_shaving_threshold_1_w"] == 300
            assert [item for item in fake.writes if item[0] == 0x1110] == [
                (0x1110, [4]), (0x1110, [0])]
            assert len([item for item in fake.writes
                        if item[0] == 0x1130]) == 1
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_peak_shaving_mode4_authorization_opt_in_and_uncommissioned_restrictions(
        tmp_path):
    def _template(path):
        path.write_text(json.dumps({
            "gateway_channel": "inverter_1",
            "gateway_address": "127.0.0.1",
            "gateway_port": 18080,
            "expected_serial_path": (
                "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0"),
            "command_token_file": str(tmp_path / "command.token"),
        }))
        path.chmod(0o600)
        return path

    auth_path = _peak_b_authorization(tmp_path)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=0, second=0, gate=False, auth=auth_path,
        fake=FakePeakModeClient(0, 0))
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")
    template_path = _template(tmp_path / "auth-template.json")
    manager.physical_authorization_template_path = template_path
    base_body = {
        "operator": "owner-on-site", "experiment_id": "auth-mode4",
        "max_commands": 6, "max_session_duration_s": 300,
        "operator_on_site": True, "independent_shutdown_ready": True,
        "explicit_write_authorization": True,
    }

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["peak_shaving_mode"]["available"] is True
            assert setup["peak_shaving_mode"]["gateway_rule_verified"] is True
            mode_scope = next(scope for scope in setup["scopes"]
                              if scope["kind"] == "operating_mode")
            assert mode_scope["allowed_values"] == [0, 3, 4]

            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_body, "peak_shaving_thresholds": True,
                      "peak_shaving_mode": True})).json()
            assert created["request_status"] == "success", created
            raw = json.loads(auth_path.read_text())
            scopes = {item["kind"]: item for item in raw["allowed_commands"]}
            assert scopes["operating_mode"]["allowed_values"] == [0, 3, 4]
            assert "peak_shaving_thresholds" in scopes
            # A prepared authorization can be cancelled before any session.
            revoked = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})).json()
            assert revoked["request_status"] == "success"
            assert revoked["removed"] is True
            assert not auth_path.exists()

            # Threshold-only opt-in is independent and does not silently grant
            # the broader [0,3,4] operating-mode scope.
            created_default = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_body, "peak_shaving_thresholds": True})).json()
            assert created_default["request_status"] == "success", created_default
            raw_default = json.loads(auth_path.read_text())
            scopes_default = {item["kind"]: item
                              for item in raw_default["allowed_commands"]}
            assert scopes_default["operating_mode"]["allowed_values"] == [
                0, 3]
            assert "peak_shaving_thresholds" in scopes_default
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})

            # Explicit peak_shaving_mode=false preserves the legacy [0,3] scope.
            created_off = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_body, "peak_shaving_thresholds": True,
                      "peak_shaving_mode": False})).json()
            assert created_off["request_status"] == "success", created_off
            raw_off = json.loads(auth_path.read_text())
            scopes_off = {item["kind"]: item
                          for item in raw_off["allowed_commands"]}
            assert scopes_off["operating_mode"]["allowed_values"] == [0, 3]
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})

            # Explicit mode-4-only opt-in authorizes Mode 4 without threshold scope.
            created_mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_body, "peak_shaving_mode": True})).json()
            assert created_mode["request_status"] == "success", created_mode
            raw_mode = json.loads(auth_path.read_text())
            scopes_mode = {item["kind"]: item
                           for item in raw_mode["allowed_commands"]}
            assert scopes_mode["operating_mode"]["allowed_values"] == [
                0, 3, 4]
            assert "peak_shaving_thresholds" not in scopes_mode
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "mode4-auth-deny"})).json()
            assert session["request_status"] == "success", session
            # With only legacy [0,3] authorization mode 4 is refused.
            created_legacy = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_body, "peak_shaving_thresholds": False})).json()
            assert created_legacy["request_status"] == "failure"
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())

    # Mode selection/restoration is independent from persistent threshold
    # modification: without threshold acceptance/commissioning, mode 4 can be
    # authorized alone but threshold modification remains unavailable.
    (tmp_path / "uncomm").mkdir()
    app2, home2, _, manager2, _, auth_path2 = _service(
        tmp_path / "uncomm", first=0, second=100, gate=False,
        fake=FakePeakModeClient(0, 100))
    template2 = _template(tmp_path / "auth-template-uncomm.json")
    manager2.physical_authorization_template_path = template2
    async def run_uncommissioned():
        client = TestClient(TestServer(app2))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home2.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["peak_shaving_mode"]["available"] is True
            assert setup["peak_shaving_thresholds"]["available"] is False
            created_mode = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/authorization",
                json={**base_body, "peak_shaving_mode": True})).json()
            assert created_mode["request_status"] == "success", created_mode
            raw_mode = json.loads(auth_path2.read_text())
            scopes_mode = {item["kind"]: item
                           for item in raw_mode["allowed_commands"]}
            assert scopes_mode["operating_mode"]["allowed_values"] == [
                0, 3, 4]
            assert "peak_shaving_thresholds" not in scopes_mode
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/authorization/revoke",
                json={})
            refused_threshold = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/authorization",
                json={**base_body, "peak_shaving_thresholds": True})).json()
            assert refused_threshold["request_status"] == "failure"
            assert refused_threshold["error_category"] == (
                "peak_shaving_thresholds_unavailable")
            # Remove operating_mode commissioning: reviewed mode 4 capability
            # is unavailable again.
            settings2 = manager2.runtime.settings
            manager2.runtime.settings = replace(
                settings2, devices=tuple(
                    replace(device, control_commissioned_commands=())
                    if device.id == home2.id else device
                    for device in settings2.devices))
            state_unc = await (await client.get(
                f"/api/v1/ems/devices/{home2.id}/control")).json()
            setup_unc = state_unc["manual_research"]["authorization_setup"]
            assert setup_unc["peak_shaving_mode"]["available"] is False
            refused_mode = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/authorization",
                json={**base_body, "peak_shaving_mode": True})).json()
            assert refused_mode["request_status"] == "failure"
            assert refused_mode["error_category"] in (
                "peak_shaving_mode_unavailable", "control_unavailable")
        finally:
            await client.close()
    asyncio.run(run_uncommissioned())

    # ARI acceptance configured but gateway 0x1110 rule still [0,3]: explicit
    # mode 4 authorization refused; threshold-only compatibility still [0,3].
    (tmp_path / "nomode4rule").mkdir()
    app3, home3, _, manager3, _, auth_path3 = _service(
        tmp_path / "nomode4rule", first=0, second=0, gate=False,
        fake=FakePeakModeClient(0, 0))
    manager3.gateway_command_capability_probe = _gateway_probe_with_peak(
        mode4=False)
    _enable_peak_class_b(manager3, "ARI-DEC-PEAK-20261222")
    template3 = _template(tmp_path / "auth-template-nomode4.json")
    manager3.physical_authorization_template_path = template3
    async def run_no_mode4_rule():
        client = TestClient(TestServer(app3))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home3.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["peak_shaving_mode"]["available"] is False
            assert "mode 4" in setup["peak_shaving_mode"]["reason"]
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/authorization",
                json={**base_body, "peak_shaving_mode": True})).json()
            assert refused["request_status"] == "failure"
            assert refused["error_category"] == "peak_shaving_mode_unavailable"
            threshold_only = await (await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/authorization",
                json={**base_body, "peak_shaving_thresholds": True})).json()
            assert threshold_only["request_status"] == "success", threshold_only
            raw = json.loads(auth_path3.read_text())
            scopes = {item["kind"]: item for item in raw["allowed_commands"]}
            assert scopes["operating_mode"]["allowed_values"] == [0, 3]
            await client.post(
                f"/api/v1/ems/devices/{home3.id}/control/authorization/revoke",
                json={})
        finally:
            await client.close()
    asyncio.run(run_no_mode4_rule())


def test_peak_shaving_mode4_expired_authorization_and_restore_renewal_retains(
        tmp_path):
    auth_path = _peak_b_authorization(tmp_path)
    fake = FakePeakModeClient(first=0, second=0)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=0, second=0, gate=False, auth=auth_path, fake=fake)
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")
    template_path = tmp_path / "auth-template-expire.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": (
            "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0"),
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_template_path = template_path

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "mode4-expiry"})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 300,
                                 "peak_shaving_threshold_2_w": 400}})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 4}})
            mode_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert mode_applied["request_status"] == "success", mode_applied
            assert mode_applied["readback"]["raw_words"] == [4]
            assert [item for item in fake.writes if item[0] == 0x1110] == [
                (0x1110, [4])]
            # Simulate operator-cancelled/expired authorization after Mode 4:
            # restore must fail closed and require restoration-only renewal.
            data = json.loads(auth_path.read_text())
            data["issued_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            data["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(data))
            auth_path.chmod(0o600)
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            assert refused["status"] == "REFUSED_AUTHORIZATION_INVALID"
            assert refused["physical_transmission"] is False
            assert [item for item in fake.writes if item[0] == 0x1110] == [
                (0x1110, [4])]

            # Restoration-only renewal is allowed for the configured ARI mode-4
            # device and includes the explicit [0,3,4] operating-mode scope so
            # current mode 4 can be returned to the captured original 0.
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["manual_research"]["restoration_renewal_available"] is True
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            raw = json.loads(auth_path.read_text())
            scopes = {item["kind"]: item for item in raw["allowed_commands"]}
            assert scopes["operating_mode"]["allowed_values"] == [0, 3, 4]
            assert "peak_shaving_thresholds" not in scopes
            assert raw["recovery_original"]["energy_storage_mode"] == 0
            assert raw["recovery_original"]["gdes_w"] == 0
            assert raw["recovery_original"]["blo_w"] == 0
            assert raw["recovery_original"]["bup_w"] == 0
            assert "peak_shaving_threshold_1_w" not in raw[
                "recovery_original"]
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert restored["persistent_thresholds_retained"] is True
            assert [item for item in fake.writes if item[0] == 0x1110] == [
                (0x1110, [4]), (0x1110, [0])]
            assert [item for item in fake.writes if item[0] == 0x1130] == [
                (0x1130, [0, 300, 0, 400])]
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
            refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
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
            refused = await (await _phase2c_bound_apply_post(client, home2.id, {"recovery_wait_s": 0})).json()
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
            applied = await (await _phase2c_bound_apply_post(client, home3.id, {"recovery_wait_s": 0})).json()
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
            applied = await (await _phase2c_bound_apply_post(client, home4.id, {"recovery_wait_s": 0})).json()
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
            refused = await (await _phase2c_bound_apply_post(client, home_b.id, {"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            assert refused["status"] == "REFUSED_RESTORATION_BUDGET_RESERVED"
            assert fake_b.writes == []
            await client.post(
                f"/api/v1/ems/devices/{home_b.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_budget())


def test_peak_shaving_class_b_valid_original_thresholds_retained_across_sessions(
        tmp_path):
    auth_path = _peak_b_authorization(tmp_path, auth_id="peak-b-valid-1")
    fake = FakePeakModeClient(first=200, second=200)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=200, second=200, gate=False, auth=auth_path, fake=fake)
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            peak = state["peak_shaving_control"]
            assert peak["restoration_classification"].startswith("B_")
            assert peak["restoration"]["mode_only_restore"] is True
            assert peak["restoration"]["exact_restoration_possible"] is False

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-b-valid"})).json()
            assert session["request_status"] == "success", session
            audit_id = session["session"]["audit_session_id"]
            assert session["session"]["peak_restoration_classification"].startswith("B_")
            assert session["session"][
                "peak_shaving_persistent_retention_selected"] is True
            assert session["request_status"] == "success"

            applied = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 100,
                                 "peak_shaving_threshold_2_w": 300}})).json()
            assert applied["request_status"] == "success", applied
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            threshold_command = next(
                item for item in reviewed["review"]["commands"]
                if item["command_type"] == PEAK_SHAVING_COMMAND_TYPE)
            assert threshold_command["restoration_classification"].startswith("B_")
            assert threshold_command["restoration_action"][
                "restoration_classification"].startswith("B_")
            result = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert result["request_status"] == "success", result
            assert fake.writes == [(0x1130, [0, 100, 0, 300])]

            for mode in (4, 3):
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": {"energy_storage_mode": mode}})).json()
                assert proposed["request_status"] == "success", proposed
                applied_mode = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                assert applied_mode["request_status"] == "success", applied_mode

            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "operating_mode"]
            assert restored["persistent_thresholds_retained"] is True
            assert restored["original_threshold_values"] == {
                "peak_shaving_threshold_1_w": 200,
                "peak_shaving_threshold_2_w": 200}
            assert restored["retained_threshold_values"] == {
                "peak_shaving_threshold_1_w": 100,
                "peak_shaving_threshold_2_w": 300}
            assert [item for item in fake.writes if item[0] == 0x1130] == [
                (0x1130, [0, 100, 0, 300])]
            assert fake.registers[0x1130] == [0, 100, 0, 300]

            audit = ControlAuditStore(
                tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                retained = [
                    event["payload"] for event in audit.physical_events(audit_id)
                    if event["event_type"] ==
                    "persistent_peak_shaving_thresholds_retained"]
                assert retained
                assert retained[-1]["original_thresholds"] == {
                    "peak_shaving_threshold_1_w": 200,
                    "peak_shaving_threshold_2_w": 200}
                assert retained[-1]["retained_thresholds"] == {
                    "peak_shaving_threshold_1_w": 100,
                    "peak_shaving_threshold_2_w": 300}
                assert audit.verify_chain(audit_id) is True
            finally:
                audit.close()
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert not auth_path.exists()

            # A repeated session sees the retained 100/300 W thresholds as its
            # captured original and never writes them back on restore.
            _peak_b_authorization(tmp_path, auth_id="peak-b-valid-2")
            second = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "peak-b-valid-repeat"})).json()
            assert second["request_status"] == "success", second
            second_audit_id = second["session"]["audit_session_id"]
            assert second["session"]["peak_restoration_classification"].startswith("B_")
            assert second["session"]["original_values"][
                "peak_shaving_threshold_1_w"] == 100
            assert second["session"]["original_values"][
                "peak_shaving_threshold_2_w"] == 300
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 4}})
            await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})
            second_restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert second_restored["request_status"] == "success", second_restored
            assert second_restored["persistent_thresholds_retained"] is True
            assert second_restored["original_threshold_values"] == {
                "peak_shaving_threshold_1_w": 100,
                "peak_shaving_threshold_2_w": 300}
            assert second_restored["retained_threshold_values"] == {
                "peak_shaving_threshold_1_w": 100,
                "peak_shaving_threshold_2_w": 300}
            assert [item for item in fake.writes if item[0] == 0x1130] == [
                (0x1130, [0, 100, 0, 300])]
            audit = ControlAuditStore(
                tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                retained = [
                    event["payload"] for event in audit.physical_events(second_audit_id)
                    if event["event_type"] ==
                    "persistent_peak_shaving_thresholds_retained"]
                assert retained
                assert retained[-1]["original_thresholds"] == {
                    "peak_shaving_threshold_1_w": 100,
                    "peak_shaving_threshold_2_w": 300}
                assert retained[-1]["retained_thresholds"] == {
                    "peak_shaving_threshold_1_w": 100,
                    "peak_shaving_threshold_2_w": 300}
            finally:
                audit.close()
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())


def test_peak_shaving_explicit_a_without_persistent_selection_and_stale_mode_restore(
        tmp_path):
    # Device acceptance alone without explicit persistent threshold scope keeps
    # the valid-original session on the exact-restoration A path.
    auth_mode_only = _write_authorization(
        tmp_path,
        authorization_id="peak-mode-only-a",
        allowed_commands=[{
            "kind": "operating_mode", "register_address": 0x1110,
            "width": 1, "function_code": 16, "allowed_values": [0, 3, 4]}])
    data = json.loads(auth_mode_only.read_text())
    data["max_commands"] = 6
    data["max_session_duration_s"] = 600
    auth_mode_only.write_text(json.dumps(data))
    auth_mode_only.chmod(0o600)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=200, second=200, gate=False,
        auth=auth_mode_only, fake=FakePeakModeClient(200, 200))
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")

    async def run_explicit_a():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "peak-a-only"})).json()
            assert session["request_status"] == "success", session
            assert session["session"]["peak_restoration_classification"].startswith("A_")
            assert session["session"][
                "peak_shaving_persistent_retention_selected"] is False
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["peak_shaving_control"][
                "restoration_classification"].startswith("A_")
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_explicit_a())

    # Exact A restoration: a delayed/stale cached mode 3 row must not block the
    # threshold restore after mode 3 -> 0 was verified by immediate FC03.
    (tmp_path / "stale_mode").mkdir()
    auth_stale = _peak_b_authorization(
        tmp_path / "stale_mode", auth_id="peak-stale-mode-auth")
    data = json.loads(auth_stale.read_text())
    for item in data["allowed_commands"]:
        if item["kind"] == "operating_mode":
            item["allowed_values"] = [0, 3]
    auth_stale.write_text(json.dumps(data))
    auth_stale.chmod(0o600)
    app2, home2, production2, manager2, fake2, auth2 = _service(
        tmp_path / "stale_mode", first=200, second=200, gate=True,
        auth=auth_stale, fake=FakePeakModeClient(200, 200))
    _seed_energy_storage_mode(production2, home2.id, 0)

    async def run_stale_mode():
        client = TestClient(TestServer(app2))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "peak-stale-mode"})).json()
            assert session["request_status"] == "success", session
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 100,
                                 "peak_shaving_threshold_2_w": 300}})
            applied = await (await _phase2c_bound_apply_post(client, home2.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            mode_applied = await (await _phase2c_bound_apply_post(client, home2.id, {"recovery_wait_s": 0})).json()
            assert mode_applied["request_status"] == "success", mode_applied
            # Insert an older delayed auxiliary telemetry row still reporting 3.
            _seed_energy_storage_mode(
                production2, home2.id, 3,
                at=datetime.now(timezone.utc) - timedelta(seconds=30))
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "operating_mode", "peak_shaving_thresholds"]
            threshold_step = restored["restoration_steps"][1]
            assert threshold_step["status"] == (
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert threshold_step["preflight"]["state_tracking"][
                "observed_mode"] == 0
            assert fake2.registers[0x1130] == [0, 200, 0, 200]
            assert [item for item in fake2.writes if item[0] == 0x1130][-1] == (
                0x1130, [0, 200, 0, 200])
            await client.post(
                f"/api/v1/ems/devices/{home2.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run_stale_mode())


def test_mode_evidence_conflict_blocks_silent_acceptance(tmp_path):
    from ari_sofar.control.mode_evidence import apply_mode_evidence
    app, home, production, manager, _, _ = _service(
        tmp_path, first=200, second=200, gate=True,
        fake=FakePeakModeClient(200, 200))
    frame = manager._fresh_frame_for_physical(home)
    apply_mode_evidence(
        frame,
        verified={"value": 0, "observed_at": "2026-12-22T22:24:55+00:00",
                  "source": "gateway_immediate_fc03_readback_after_fc16"})
    measurement = frame.measurements["energy_management_mode"]
    assert measurement.usable and measurement.value == 0
    # A newer cached observation contradicting the verified readback fails
    # closed instead of silently overriding it.
    measurement.observed_at = "2026-12-22T22:24:56+00:00"
    measurement.value = 3
    measurement.quality = "valid"
    result = apply_mode_evidence(
        frame,
        verified={"value": 0, "observed_at": "2026-12-22T22:24:55+00:00",
                  "source": "gateway_immediate_fc03_readback_after_fc16"},
        last_change_at="2026-12-22T22:24:55+00:00")
    assert result["status"] == "conflict"
    assert frame.measurements["energy_management_mode"].quality == "invalid"
    assert frame.measurements["energy_management_mode"].value is None
    blocker = {"blockers": [], "blocker_codes": [], "ready": True}
    manager._apply_mode_evidence_preflight_blockers(blocker, frame)
    assert "energy_management_mode_conflicting_evidence" in blocker[
        "blocker_codes"]
    assert blocker["ready"] is False


def test_peak_shaving_class_b_restart_recovery_preserves_policy(tmp_path):
    auth_path = _peak_b_authorization(tmp_path, auth_id="peak-b-restart")
    app, home, production, manager, fake, _ = _service(
        tmp_path, first=200, second=200, gate=False, auth=auth_path,
        fake=FakePeakModeClient(200, 200))
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "peak-b-restart"})).json()
            assert session["request_status"] == "success", session
            original_session_id = session["session"]["session_id"]
            assert session["session"][
                "peak_restoration_classification"].startswith("B_")
            # Simulate application restart: drop in-memory sessions and reload
            # immutable recovery snapshots from disk.
            manager._sessions.clear()
            manager._load_unresolved_recovery_sessions()
            recovered = manager._sessions[home.id]
            assert recovered["session_id"] == original_session_id
            assert recovered["peak_restoration_classification"].startswith("B_")
            assert recovered["peak_shaving_persistent_retention_selected"] is True
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["session"]["status"] == "recovered_pending_readback"
            assert state["session"]["peak_restoration_classification"].startswith("B_")
            assert state["session"][
                "peak_shaving_persistent_retention_selected"] is True
            assert state["peak_shaving_control"][
                "restoration_classification"].startswith("B_")
            assert state["peak_shaving_control"]["restoration"][
                "mode_only_restore"] is True
        finally:
            await client.close()
    asyncio.run(run())


def test_standard_passive_authorization_with_persistent_thresholds_and_stale_peak_proposal(
        tmp_path):
    auth_path = _write_authorization(
        tmp_path,
        authorization_id="standard-passive-no-peak-optin",
        allowed_commands=[
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 20
    data["max_session_duration_s"] = 3600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    fake = FakePeakModeClient(200, 200)
    app, home, production, manager, _, _ = _service(
        tmp_path, first=200, second=200, gate=False,
        auth=auth_path, fake=fake)
    _enable_peak_class_b(manager, "ARI-DEC-PEAK-20261222")
    _seed_energy_storage_mode(production, home.id, 0)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["peak_shaving_control"]["actual"] == {
                "peak_shaving_threshold_1_w": 200,
                "peak_shaving_threshold_2_w": 200}
            assert state["control_capabilities"]
            compat = state["control_capabilities"].get(
                "operating_mode_compatibility") or {}
            # Gateway/device advertise [0,3,4], authorization remains legacy
            # standard Passive [0,3] with no Peak Shaving opt-in scope.
            assert compat.get("peak_shaving_mode_4_supported") is True
            setup_target = next(
                item for item in state["manual_research"][
                    "authorization_setup"]["scopes"]
                if item["kind"] == "operating_mode")
            assert setup_target["allowed_values"] == [0, 3, 4]
            assert state["manual_research"]["authorization_setup"][
                "peak_shaving_mode"]["gateway_rule"]["allowed_values"] == [
                    0, 3, 4]
            raw_auth = json.loads(auth_path.read_text())
            mode_scope = next(
                item for item in raw_auth["allowed_commands"]
                if item["kind"] == "operating_mode")
            assert mode_scope["allowed_values"] == [0, 3]
            assert all(item["kind"] != "peak_shaving_thresholds"
                       for item in raw_auth["allowed_commands"])

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "operator",
                      "experiment_id": "passive-regression"})).json()
            assert session["request_status"] == "success", session
            assert session["session"]["peak_restoration_classification"].startswith("A_")
            assert session["session"][
                "peak_shaving_persistent_retention_selected"] is False
            assert session["session"]["original_values"][
                "peak_shaving_threshold_1_w"] == 200
            assert session["session"]["original_values"][
                "peak_shaving_threshold_2_w"] == 200

            # Reproduce the 22:53 session: a Peak Shaving threshold edit was
            # proposed while standard Passive authorization lacked that scope.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"peak_shaving_threshold_1_w": 100}})).json()
            assert proposed["request_status"] == "success", proposed
            peak_review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert peak_review["review"]["executable"] is False
            assert peak_review["review"]["non_executable_reasons"] == [
                "Active authorization lacks the exact 0x1130/4 Peak Shaving "
                "thresholds block scope."]
            assert peak_review["review"]["status_reason"] == (
                peak_review["review"]["non_executable_reasons"][0])
            assert [item["command_type"] for item in
                    peak_review["review"]["commands"]] == [
                PEAK_SHAVING_COMMAND_TYPE]

            # Requesting Passive 3 while that hidden threshold change remained
            # produced a mixed-proposal refusal. The backend reports the exact
            # reason in non_executable_reasons/status_reason, not blockers.
            mixed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert mixed["request_status"] == "success", mixed
            mixed_review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            review = mixed_review["review"]
            assert review["executable"] is False
            assert review["status"] == "prepared_review_only"
            assert "blockers" not in review
            assert review["non_executable_reasons"] == [
                "Proposal must contain exactly one reviewed command: "
                "Passive schedule, operating mode, or Unbalanced Support."]
            assert review["status_reason"] == review["non_executable_reasons"][0]
            assert isinstance(review["applicable_blockers"], list)
            assert all(blocker["code"] != "peak_shaving_thresholds_unavailable"
                       for blocker in review["applicable_blockers"])

            # Viewer mode Apply now resets hidden Peak Shaving proposal residue
            # to its verified current value before proposing the single mode
            # command. No threshold write is requested.
            reset = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {
                    "energy_storage_mode": 3,
                    "peak_shaving_threshold_1_w": 200,
                    "peak_shaving_threshold_2_w": 200,
                }})).json()
            assert reset["request_status"] == "success", reset
            assert reset["changed_values"].get("energy_storage_mode") == 3
            assert "peak_shaving_threshold_1_w" not in reset["changed_values"]
            mode_review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert mode_review["review"]["executable"] is True, mode_review
            assert mode_review["review"]["non_executable_reasons"] == []
            assert mode_review["review"]["changed_categories"] == [
                "operating_mode_selection"]
            assert [item["command_type"] for item in
                    mode_review["review"]["commands"]] == [
                "prepare_operating_mode_transition"]
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert fake.writes[-1] == (0x1110, [3])

            # Schedule application uses the verified mode and leaves persistent
            # 200/200 W thresholds untouched.
            proposed_schedule = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": -150, "blo_w": 50,
                                 "bup_w": 400}})).json()
            assert proposed_schedule["request_status"] == "success", (
                proposed_schedule)
            schedule_review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert schedule_review["review"]["executable"] is True, (
                schedule_review)
            schedule_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert schedule_applied["request_status"] == "success", (
                schedule_applied)
            assert fake.registers[0x1110] == [3]
            assert fake.registers[0x1130] == [0, 200, 0, 200]

            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "passive_schedule", "operating_mode"]
            assert fake.registers[0x1110] == [0]
            assert fake.registers[0x1187] == [0] * 6
            assert fake.registers[0x1130] == [0, 200, 0, 200]
            assert all(address != 0x1130 for address, _ in fake.writes)
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())


def test_peak_shaving_preflight_independent_changes_and_contradiction_rejection(
        tmp_path):
    from copy import deepcopy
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
                        "peak_shaving_threshold_2_w": 600},
        current_value={"peak_shaving_threshold_1_w": 500,
                       "peak_shaving_threshold_2_w": 600},
        changes={
            "peak_shaving_threshold_1_w": {"original": 500,
                                           "proposed": 510},
        },
        action="apply", physical_threshold_writes_enabled=True)
    import_only = evaluate_peak_shaving_thresholds_preflight(**base)
    assert import_only["ready"] is True, import_only
    assert import_only["state_tracking"]["proposed"] == {
        "peak_shaving_threshold_1_w": 510,
        "peak_shaving_threshold_2_w": 600}

    export_only = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "proposed_value": {"peak_shaving_threshold_1_w": 500,
                           "peak_shaving_threshold_2_w": 610},
        "changes": {
            "peak_shaving_threshold_2_w": {"original": 600,
                                           "proposed": 610},
        }})
    assert export_only["ready"] is True, export_only

    both = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "proposed_value": {"peak_shaving_threshold_1_w": 510,
                           "peak_shaving_threshold_2_w": 610},
        "changes": {
            "peak_shaving_threshold_1_w": {"original": 500,
                                           "proposed": 510},
            "peak_shaving_threshold_2_w": {"original": 600,
                                           "proposed": 610},
        }})
    assert both["ready"] is True, both

    no_change = evaluate_peak_shaving_thresholds_preflight(**{
        **base, "changes": {}})
    assert no_change["ready"] is False
    assert "no_peak_shaving_thresholds_change" in no_change["blocker_codes"]

    incomplete = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "proposed_value": {"peak_shaving_threshold_1_w": 510}})
    assert incomplete["ready"] is False
    assert "peak_shaving_threshold_values_not_allowed" in incomplete[
        "blocker_codes"]

    # The unchanged threshold must be preserved from verified current state,
    # and a changed-field entry must agree with the complete proposed block.
    contradictory_missing_key = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "proposed_value": {"peak_shaving_threshold_1_w": 510,
                           "peak_shaving_threshold_2_w": 610}})
    assert contradictory_missing_key["ready"] is False
    assert "peak_shaving_thresholds_change_set_contradiction" in (
        contradictory_missing_key["blocker_codes"])
    contradictory_entry = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "changes": {
            "peak_shaving_threshold_1_w": {"original": 500,
                                           "proposed": 599},
        }})
    assert contradictory_entry["ready"] is False
    assert "peak_shaving_thresholds_change_set_contradiction" in (
        contradictory_entry["blocker_codes"])
    contradictory_original = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "changes": {
            "peak_shaving_threshold_1_w": {"original": 501,
                                           "proposed": 510},
        }})
    assert contradictory_original["ready"] is False
    assert "peak_shaving_thresholds_change_set_contradiction" in (
        contradictory_original["blocker_codes"])

    # Stale/different persisted readback is still refused before any write.
    stale_evidence = deepcopy(evidence)
    stale_evidence["configuration_readback"][
        "peak_shaving_threshold_1_w"]["value"] = 550
    stale = evaluate_peak_shaving_thresholds_preflight(**{
        **base, "evidence": stale_evidence})
    assert stale["ready"] is False
    assert "persisted_peak_shaving_thresholds_mismatch" in stale[
        "blocker_codes"]

    # Recovery/restoration may also change only one threshold; the complete
    # atomic target still contains both original values.
    restore_one = evaluate_peak_shaving_thresholds_preflight(**{
        **base,
        "action": "restore",
        "current_value": {"peak_shaving_threshold_1_w": 510,
                          "peak_shaving_threshold_2_w": 600},
        "proposed_value": {"peak_shaving_threshold_1_w": 500,
                           "peak_shaving_threshold_2_w": 600},
        "changes": {
            "peak_shaving_threshold_1_w": {"original": 510,
                                           "proposed": 500},
        }})
    assert restore_one["ready"] is True, restore_one
    assert restore_one["state_tracking"]["proposed"] == {
        "peak_shaving_threshold_1_w": 500,
        "peak_shaving_threshold_2_w": 600}


def test_ari_mode4_mode_only_authorization_transitions_without_threshold_writes(
        tmp_path):
    auth_path = _write_authorization(
        tmp_path, authorization_id="ari-mode-only-transition",
        allowed_commands=[
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3, 4]},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    fake = FakePeakModeClient(0, 100)
    fake.registers[0x1110] = [4]
    app, home, production, manager, _, _ = _service(
        tmp_path, first=0, second=100, gate=False, auth=auth_path, fake=fake)
    _seed_energy_storage_mode(production, home.id, 4)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["peak_shaving_mode"]["available"] is True
            assert setup["peak_shaving_thresholds"]["available"] is False
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "ari-mode-only"})).json()
            assert session["request_status"] == "success", session
            assert session["session"]["original_values"][
                "energy_storage_mode"] == 4
            for values, label in (
                    ({"energy_storage_mode": 3}, "mode3"),
                    ({"gdes_w": 0, "blo_w": 50, "bup_w": 400}, "schedule")):
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": values})).json()
                assert proposed["request_status"] == "success", (label, proposed)
                reviewed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/review",
                    json={})).json()
                assert reviewed["review"]["executable"] is True, (
                    label, reviewed["review"]["non_executable_reasons"])
                applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                assert applied["request_status"] == "success", (label, applied)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in
                    restored["restoration_steps"]] == [
                "passive_schedule", "operating_mode"]
            assert fake.registers[0x1110] == [4]
            assert fake.registers[0x1187] == [0] * 6
            assert fake.registers[0x1130] == [0, 0, 0, 100]
            assert not any(address == 0x1130 for address, _ in fake.writes)
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert not auth_path.exists()
        finally:
            await client.close()
    asyncio.run(run())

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
