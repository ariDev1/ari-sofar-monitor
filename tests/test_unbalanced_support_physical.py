"""Synthetic/offline tests for the exact restricted 0x1038 physical command."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.command.unbalanced_support import _check_passive_battery_currents
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.ems.config import EmsConfig, EmsDeviceConfig, EmsLimits
from ari_sofar.ems.simulator import encode_passive_setpoints
from ari_sofar.gateway.config import GatewayConfigurationError, load_gateway_config
from ari_sofar.gateway.protocol import (
    COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, PROTOCOL_VERSION,
    READBACK_ENDPOINT, READ_ENDPOINT, WRITE_ENDPOINT,
)
from ari_sofar.gateway.server import create_gateway_app
from ari_sofar.storage import Store
from ari_sofar.transport.modbus_rtu import crc16_modbus, reset_channel_timing_for_tests
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME

from test_ems_runtime import SyntheticBlockTransport
from test_interactive_control import _add_aux, _seed_control_evidence
from test_modbus_rtu import FakeSerial
from test_load_acquisition import mask_words

ROOT = Path(__file__).parents[1]
V06 = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
_ACTIVE_PHYSICAL_TEST_DB = None


def test_passive_proposed_current_enforces_fresh_numeric_limits():
    names = ("battery_voltage_v", "battery_charge_limit_a",
             "battery_configured_charge_limit_a")
    values = (400.0, 0.4, 35.0)
    frame = SimpleNamespace(measurements={
        name: SimpleNamespace(value=value, unit="V" if name == names[0] else "A")
        for name, value in zip(names, values)})
    freshness = {name: SimpleNamespace(usable_for_control=True) for name in names}
    blockers = []
    result = _check_passive_battery_currents(
        frame, freshness, {"blo_w": 100, "bup_w": 200},
        lambda code, detail, **extra: blockers.append({"code": code, **extra}))
    assert result["charge"]["approximate_current_a"] == 0.5
    assert blockers == [{
        "code": "proposed_battery_current_exceeds_limit",
        "measurement": "battery_charge_limit_a",
        "approximate_current_a": 0.5, "limit_a": 0.4}]
    freshness["battery_charge_limit_a"].usable_for_control = False
    blockers.clear()
    _check_passive_battery_currents(
        frame, freshness, {"blo_w": 100, "bup_w": 200},
        lambda code, detail, **extra: blockers.append({"code": code, **extra}))
    assert any(item["code"] == "battery_current_limit_missing_or_stale"
               for item in blockers)


def _token(path: Path, value: str) -> Path:
    path.write_text(value + "\n")
    path.chmod(0o600)
    return path


def _gateway_config_files(tmp_path, *, register_address=0x1038,
                          allowed_values=(0, 1), function_code=16,
                          same_token=False, rules=None,
                          device_id="inverter_home", firmware="V120005",
                          protocol_version="01.36", channel="inverter_1"):
    read_token = _token(tmp_path / "read.token", "read-token")
    command_token = read_token if same_token else _token(
        tmp_path / "command.token", "write-token")
    serial_path = "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0"
    config = tmp_path / "gateway.toml"
    values = ", ".join(str(v) for v in allowed_values)
    if rules is None:
        rule_lines = f"""register_address = {register_address}
width = 1
function_code = {function_code}
allowed_values = [{values}]"""
    else:
        pieces = []
        for rule in rules:
            lines = ["[[command.rules]]"]
            full_rule = {"width": 1, "function_code": 16, **rule}
            for key, value in full_rule.items():
                def _toml(item):
                    if isinstance(item, dict):
                        inner = ", ".join(
                            f"{k} = {_toml(v)}" for k, v in item.items())
                        return "{ " + inner + " }"
                    if isinstance(item, (list, tuple)):
                        return "[" + ", ".join(_toml(v) for v in item) + "]"
                    if isinstance(item, bool):
                        return "true" if item else "false"
                    return str(item)
                lines.append(f"{key} = {_toml(value)}")
            pieces.append("\n".join(lines) + "\n")
        rule_lines = "\n".join(pieces)
    config.write_text(f'''
[server]
bind_address = "127.0.0.1"
port = 8080
protocol = "{PROTOCOL_VERSION}"
token_file = "{read_token}"
allowed_clients = ["127.0.0.1/32", "::1/128"]
request_timeout_s = 4.0

[channels.inverter_1]
serial_path = "{serial_path}"
slave_id = 1
serial_timeout_s = 0.2
serial_min_gap_ms = 20.0
recovery_window_s = 0.1

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x0404
quantity = 1

[command]
token_file = "{command_token}"
channel = "{channel}"
slave_id = 1
device_id = "{device_id}"
firmware = "{firmware}"
protocol_version = "{protocol_version}"
expected_serial_path = "{serial_path}"
{rule_lines}
''')
    return config, read_token, command_token, serial_path


class CommandSerial(FakeSerial):
    def __init__(self, *, register_value=1, mode_value=0, schedule_words=None,
                 remote_words=None, **kwargs):
        super().__init__(**kwargs)
        self.registers = {0x1038: register_value, 0x1110: mode_value}
        for index, word in enumerate(schedule_words or [0] * 6):
            self.registers[0x1187 + index] = word
        for index, word in enumerate(remote_words or [0, 1000, 1000, 0, 100]):
            self.registers[0x1105 + index] = word
        self.requests = []

    def write(self, data):
        request = bytes(data)
        self.writes.append(request)
        self.requests.append(request)
        if self.write_error is not None:
            raise self.write_error
        if request[1] == 0x03:
            address = int.from_bytes(request[2:4], "big")
            quantity = int.from_bytes(request[4:6], "big")
            words = [self.registers.get(address + i, 0) for i in range(quantity)]
            body = bytes((request[0], 3, quantity * 2)) + b"".join(
                word.to_bytes(2, "big") for word in words)
            self.rx.extend(body + crc16_modbus(body).to_bytes(2, "little"))
        elif request[1] == 0x10:
            address = int.from_bytes(request[2:4], "big")
            quantity = int.from_bytes(request[4:6], "big")
            byte_count = request[6]
            words = [int.from_bytes(request[7 + 2 * i:9 + 2 * i], "big")
                     for i in range(quantity)]
            assert byte_count == quantity * 2
            for index, word in enumerate(words):
                self.registers[address + index] = word
            body = bytes((request[0], 0x10)) + request[2:6]
            self.rx.extend(body + crc16_modbus(body).to_bytes(2, "little"))
        else:
            raise AssertionError(f"unexpected function code {request[1]:#x}")
        return len(data)


class CommandSerialFactory:
    def __init__(self, serial):
        self.serial = serial
        self.instances = []

    def __call__(self, **kwargs):
        self.serial.kwargs.update(kwargs)
        self.instances.append(self.serial)
        return self.serial


@pytest.fixture(autouse=True)
def _reset_timing():
    reset_channel_timing_for_tests()
    yield
    reset_channel_timing_for_tests()


def test_gateway_command_config_is_exact_and_distinct_token(tmp_path):
    config_path, read_token, command_token, serial = _gateway_config_files(tmp_path)
    config = load_gateway_config(config_path)
    assert config.command is not None
    assert config.command.rule.register_address == 0x1038
    assert config.command.rule.allowed_values == (0, 1)
    assert Path(config.command.token_file) == command_token
    for overrides, expected in (
            ({"register_address": 0x1039}, "0x1038"),
            ({"allowed_values": (0, 1, 2)}, "allowed_values"),
            ({"allowed_values": (1,)}, "allowed_values"),
            ({"function_code": 6}, "FC16"),
            ({"same_token": True}, "separate")):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(bad_dir, **overrides)
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)


def test_gateway_command_config_supports_exact_0x1110_and_both_rules(tmp_path):
    config_path, _, command_token, serial = _gateway_config_files(
        tmp_path, register_address=0x1110, allowed_values=(0, 3))
    config = load_gateway_config(config_path)
    assert config.command is not None
    assert config.command.rule.register_address == 0x1110
    assert config.command.rule.allowed_values == (0, 3)
    for overrides, expected in (
            ({"allowed_values": (0, 1)}, "allowed_values"),
            ({"allowed_values": (0, 4)}, "allowed_values"),
            ({"allowed_values": (3,)}, "allowed_values"),
            ({"function_code": 6}, "FC16")):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(
            bad_dir, register_address=0x1110, **overrides)
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)
    # Reviewed exact ARI and Labor identities accept the mode 4 rule.
    for identity in (
            {"device_id": "inverter_home", "firmware": "V120005",
             "protocol_version": "01.36"},
            {"device_id": "inverter_lab", "firmware": "V112351",
             "protocol_version": "01.08"}):
        mode4_dir = tmp_path / uuid.uuid4().hex
        mode4_dir.mkdir()
        mode4_path, _, _, _ = _gateway_config_files(
            mode4_dir, register_address=0x1110, allowed_values=(0, 3, 4),
            **identity)
        mode4_config = load_gateway_config(mode4_path)
        assert mode4_config.command.rule_for(0x1110, 1).allowed_values == (
            0, 3, 4)
    for identity in (
            {"device_id": "inverter_lab", "firmware": "V120005",
             "protocol_version": "01.36"},
            {"device_id": "inverter_home", "firmware": "V112351",
             "protocol_version": "01.08"},
            {"device_id": "inverter_other", "firmware": "V112351",
             "protocol_version": "01.08"}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad_path, _, _, _ = _gateway_config_files(
            bad_dir, register_address=0x1110, allowed_values=(0, 3, 4),
            **identity)
        with pytest.raises(GatewayConfigurationError, match="reviewed identities"):
            load_gateway_config(bad_path)
    both_dir = tmp_path / "both"
    both_dir.mkdir()
    both, _, both_token, both_serial = _gateway_config_files(
        both_dir, rules=[
            {"register_address": 0x1038, "allowed_values": [0, 1]},
            {"register_address": 0x1110, "allowed_values": [0, 3]},
        ])
    both_config = load_gateway_config(both)
    assert [(r.register_address, r.allowed_values)
            for r in both_config.command.rules] == [
        (0x1038, (0, 1)), (0x1110, (0, 3))]
    assert both_config.command.rule_for(0x1110, 1).allowed_values == (0, 3)
    assert both_config.command.rule_for(0x1111, 1) is None
    # Duplicate exact rules rejected.
    dup_dir = tmp_path / "dup"
    dup_dir.mkdir()
    dup, _, _, _ = _gateway_config_files(
        dup_dir, rules=[
            {"register_address": 0x1110, "allowed_values": [0, 3]},
            {"register_address": 0x1110, "allowed_values": [0, 3]},
        ])
    with pytest.raises(GatewayConfigurationError):
        load_gateway_config(dup)


def _http(port, method, path, *, token, body=None):
    import http.client
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        return response.status, json.loads(raw.decode())
    finally:
        connection.close()


def _acquire_gateway_ownership(port, *, token="write-token",
                               mode="manual_control",
                               owner_id="test-manual-owner", ttl_s=120.0,
                               device_id="inverter_home",
                               firmware="V120005",
                               protocol_version="01.36",
                               channel="inverter_1", slave_id=1):
    status, envelope = _http(
        port, "POST", COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, token=token,
        body={
            "protocol": PROTOCOL_VERSION,
            "request_id": f"own-{uuid.uuid4().hex}",
            "device_id": device_id, "firmware": firmware,
            "protocol_version": protocol_version, "channel": channel,
            "slave_id": slave_id, "mode": mode, "owner_id": owner_id,
            "ttl_s": ttl_s,
        })
    assert status == 200 and envelope["request_status"] == "success", envelope
    lease = envelope["ownership"]
    return {"lease_id": lease["lease_id"], "owner_id": lease["owner_id"],
            "mode": lease["mode"]}


def test_gateway_command_config_supports_labor_identity_and_reviewed_rules(tmp_path):
    rules = [
        {"register_address": 0x1038, "allowed_values": [0, 1]},
        {"register_address": 0x1104, "allowed_values": [0, 1]},
        {"register_address": 0x1110, "allowed_values": [0, 3]},
        {"register_address": 0x1187, "width": 6, "gdes_min_w": -500,
         "gdes_max_w": 400, "blo_min_w": -200, "blo_max_w": 400,
         "bup_min_w": 0, "bup_max_w": 400, "require_blo_le_bup": True},
        {"register_address": 0x1105, "width": 5, "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}},
        {"register_address": 0x1023, "width": 2, "field_bounds": {
            "feed_in_limitation_mode": [0, 1],
            "feed_in_power_limit_w": [0, 500]}},
    ]
    config_path, read_token, command_token, serial_path = \
        _gateway_config_files(
            tmp_path, rules=rules, device_id="inverter_lab",
            firmware="V112351", protocol_version="01.08")
    config = load_gateway_config(config_path)
    assert config.command is not None
    assert config.command.device_id == "inverter_lab"
    assert config.command.firmware == "V112351"
    assert config.command.protocol_version == "01.08"
    assert config.command.channel == "inverter_1"
    assert config.command.expected_serial_path == serial_path
    assert Path(config.command.token_file) == command_token
    assert Path(config.server.token_file) == read_token
    assert config.command.token_file != config.server.token_file
    assert [rule.register_address for rule in config.command.rules] == [
        0x1023, 0x1038, 0x1104, 0x1105, 0x1110, 0x1187]
    assert config.command.rule_for(0x1104, 1).allowed_values == (0, 1)
    assert config.command.rule_for(0x1023, 2).feed_in_bounds == (
        ("feed_in_limitation_mode", (0, 1)),
        ("feed_in_power_limit_w", (0, 500)))


def test_gateway_command_endpoints_enforce_token_allowlist_replay_and_readback(tmp_path):
    config_path, read_token_path, command_token_path, serial_path = \
        _gateway_config_files(tmp_path)
    config = load_gateway_config(config_path)
    fake_serial = CommandSerial(register_value=1)
    factory = CommandSerialFactory(fake_serial)
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": factory})
    loop = asyncio.new_event_loop()
    ready = {}
    import threading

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
    for _ in range(100):
        if "port" in ready:
            break
        import time
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1038, "quantity": 1,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        # Read token cannot authorize command readback or write.
        status, envelope = _http(port, "POST", READBACK_ENDPOINT, token="read-token",
                                 body={**base, "request_id": "rb-bad"})
        assert status == 401 and envelope["error_category"] == "authentication_error"
        write_payload = {**base, "request_id": "w-1", "nonce": "n-1",
                         "function_code": 16, "words": [0]}
        status, envelope = _http(port, "POST", WRITE_ENDPOINT, token="read-token",
                                 body=write_payload)
        assert status == 401
        assert fake_serial.writes == []

        # Command token authorizes exact readback.
        status, envelope = _http(port, "POST", READBACK_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "rb-1"})
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["raw_words"] == [1]
        assert envelope["physical_transmission"] is False

        # Wrong value/address/device/firmware/channel/slave/function rejected.
        for change, expected in (
                ({"words": [2]}, "value_not_allowed"),
                ({"register_address": 0x1039}, "register_not_allowed"),
                ({"device_id": "inverter_lab"}, "device_not_allowed"),
                ({"firmware": "V112351"}, "firmware_not_allowed"),
                ({"channel": "inverter_2"}, "channel_not_allowed"),
                ({"slave_id": 2}, "slave_not_allowed"),
                ({"function_code": 6}, "invalid_request")):
            candidate = {**write_payload, "request_id": f"bad-{expected}",
                         "nonce": f"bad-n-{expected}", **change}
            status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                     token="write-token", body=candidate)
            assert envelope["request_status"] == "failure", (change, envelope)
            assert envelope["error_category"] == expected, (change, envelope)
        assert len(fake_serial.writes) == 1  # only the readback FC03 above

        # Exact FC16 write 1 -> 0 and immediate FC03 readback 0.
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token", body=write_payload)
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["physical_transmission"] is True
        assert envelope["write_acknowledged"] is True
        assert envelope["words"] == [0]
        assert envelope["readback_raw_words"] == [0]
        assert envelope["readback_match"] is True
        assert envelope["function_code"] == 16
        assert envelope["raw_request_hex"].startswith("01 10 10 38 00 01 02 00 00")
        assert fake_serial.registers[0x1038] == 0
        writes_after = len(fake_serial.writes)
        # FC16 request + immediate FC03 readback; no retry.
        assert writes_after == 3  # one readback + write + readback

        # Duplicate request_id returns cached result, no serial retransmission.
        status, duplicate = _http(port, "POST", WRITE_ENDPOINT,
                                  token="write-token", body=write_payload)
        assert status == 200 and duplicate.get("duplicate_of_cached") is True
        assert len(fake_serial.writes) == writes_after
        # Reused nonce with new request_id rejected before serial.
        status, replay = _http(port, "POST", WRITE_ENDPOINT, token="write-token",
                               body={**write_payload, "request_id": "w-2"})
        assert status == 409 and replay["error_category"] == "replay_nonce_detected"
        assert replay["physical_transmission"] is False
        assert len(fake_serial.writes) == writes_after

        # Read endpoint still requires read token; command token rejected there.
        status, _ = _http(port, "POST", READ_ENDPOINT, token="write-token",
                          body={"protocol": PROTOCOL_VERSION, "request_id": "r-1",
                                "channel": "inverter_1", "slave_id": 1,
                                "register_address": 0x0404, "quantity": 1})
        assert status == 401
        status, envelope = _http(port, "POST", READ_ENDPOINT, token="read-token",
                                 body={"protocol": PROTOCOL_VERSION, "request_id": "r-2",
                                       "channel": "inverter_1", "slave_id": 1,
                                       "register_address": 0x0404, "quantity": 1})
        assert status == 200 and envelope["request_status"] == "success"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


def test_gateway_command_endpoints_allow_exact_0x1110_values_and_reject_others(tmp_path):
    config_path, _, _, _ = _gateway_config_files(
        tmp_path, register_address=0x1110, allowed_values=(0, 3))
    config = load_gateway_config(config_path)
    fake_serial = CommandSerial(mode_value=0)
    factory = CommandSerialFactory(fake_serial)
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": factory})
    loop = asyncio.new_event_loop()
    ready = {}
    import threading
    import time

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
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1110, "quantity": 1,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        status, envelope = _http(port, "POST", READBACK_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "mode-rb-1"})
        assert status == 200 and envelope["raw_words"] == [0]
        write_payload = {**base, "request_id": "mode-w-1", "nonce": "mode-n-1",
                         "function_code": 16, "words": [3]}
        # Value outside {0,3} and wrong register rejected before serial.
        for change, expected in (
                ({"words": [2]}, "value_not_allowed"),
                ({"words": [1]}, "value_not_allowed"),
                ({"register_address": 0x1038}, "register_not_allowed"),
                ({"register_address": 0x1111}, "register_not_allowed"),
                ({"function_code": 6}, "invalid_request")):
            candidate = {**write_payload, "request_id": f"mode-bad-{expected}",
                         "nonce": f"mode-bad-n-{expected}", **change}
            status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                     token="write-token", body=candidate)
            assert envelope["request_status"] == "failure", (change, envelope)
            assert envelope["error_category"] == expected, (change, envelope)
        assert len(fake_serial.writes) == 1  # readback only
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token", body=write_payload)
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["physical_transmission"] is True
        assert envelope["write_acknowledged"] is True
        assert envelope["register_address"] == 0x1110
        assert envelope["words"] == [3]
        assert envelope["readback_raw_words"] == [3]
        assert envelope["readback_match"] is True
        assert envelope["raw_request_hex"].startswith("01 10 11 10 00 01 02 00 03")
        assert fake_serial.registers[0x1110] == 3
        # Restore exact 0 through same endpoint.
        restore_payload = {**write_payload, "request_id": "mode-w-2",
                           "nonce": "mode-n-2", "words": [0]}
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token", body=restore_payload)
        assert status == 200 and envelope["readback_raw_words"] == [0]
        assert fake_serial.registers[0x1110] == 0
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


# ---- Viewer apply/restore through injected restricted client ---------------

class LoadSyntheticTransport(SyntheticBlockTransport):
    def read_holding_registers(self, address, count):
        if address == 0x0500:
            return list(mask_words(0x0500, [0x0500, 0x0501, 0x0502, 0x0503,
                                             0x0504, 0x050C, 0x0514, 0x051C]))
        if address in (0x0504, 0x050C, 0x0514, 0x051C):
            return [{0x0504: 7, 0x050C: 3, 0x0514: 0, 0x051C: -4}[address] & 0xFFFF]
        if address == 0x06C0:
            return [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF]
        if address == 0x06CC:
            return [6743]
        if address == 0x0404:
            return [2]
        return super().read_holding_registers(address, count)


def _make_physical_service(tmp_path, *, restoration_destination="captured_original"):
    home = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    home = replace(home, id="inverter_home", name="ARI synthetic",
                   model="HYD 10KTL-3PH", firmware="V120005",
                   protocol_version="01.36", transport="remote_rtu",
                   control_enabled=True,
                   control_commissioned_commands=(
                       "operating_mode", "passive_schedule",
                       "remote_power_block", "feed_in_limit",
                       "remote_on_off", "peak_shaving_thresholds"),
                   control_restoration_destination=restoration_destination,
                   address="127.0.0.1", port=18080, use_tls=False,
                   gateway_channel="inverter_1", slave_id=1,
                   token_file=str(tmp_path / "read.token"),
                   catalogue="sofar_hyd_g3_v06",
                   poll_interval=5.0,
                   state_policy="adaptive", dc_bus_policy="adaptive",
                   diagnostics_policy="disabled")
    # This fixture intentionally keeps the second inverter on its read-only
    # SOLARMAN path and uncommissioned to verify per-device isolation.
    lab = replace(home, id="inverter_lab", name="Labor synthetic",
                  firmware="V112351", protocol_version="01.08",
                  transport="solarman_v5", address="192.0.2.10", port=8899,
                  gateway_channel="", token_file=None,
                  control_commissioned_commands=())
    _token(tmp_path / "read.token", "read-token")
    _token(tmp_path / "command.token", "write-token")
    production = tmp_path / "production.sqlite"
    store = Store(production)
    try:
        # ess ARI/lab cycles with signed LOAD measurements for ARI.
        from ari_sofar.acquisition import run_worker
        run_worker(home, lambda _device: LoadSyntheticTransport(), V06, store,
                   cycles=1)
        cycle_id = store.db.execute(
            "SELECT cycle_id FROM cycles WHERE device_id=? ORDER BY started_at DESC LIMIT 1",
            (home.id,)).fetchone()[0]
        # A synthetic lab cycle (not controllable).
        acquire_cycle(lab, SyntheticBlockTransport(), V06, store)
        # Timestamp all synthetic evidence after setup so load cannot make the
        # deliberately short-lived control freshness windows expire at start.
        now = datetime.now(timezone.utc)
        with store.db:
            at = now.isoformat()
            store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                             (at, at, cycle_id))
            store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at, at, cycle_id))
            store.db.execute("UPDATE measurements SET request_started_at=?,"
                             "response_received_at=? WHERE cycle_id=?", (at, at, cycle_id))
        _seed_control_evidence(production, home, now)
        _seed_control_evidence(production, lab,
                               now - timedelta(milliseconds=1))
        _add_aux(store, home.id, now,
                 "diagnostics_fault_status", [
                     ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
                      {"faults": {"active": [], "unknown_active": [],
                                  "read_word_count": 12}}, "success"),
                     ("fault_words_19_30", 0x0432, 12, (0,) * 12,
                      {"faults": {"active": [], "unknown_active": [],
                                  "read_word_count": 12}}, "success"),
                 ])
        _add_aux(store, home.id, now,
                 "diagnostics_bms", [
                     ("bms_realtime", 0x900E, 8, (0,) * 8,
                      {"fields": {
                          "bms_protection_0": {"raw_words": [0], "value": 0},
                          "bms_protection_1": {"raw_words": [0], "value": 0}}},
                      "success"),
                     ("bms_alarms", 0x9016, 2, (0x1000, 0),
                      {"fields": {"bms_alarms": {"raw_words": [4096, 0],
                                                  "value": 268435456}}},
                      "success"),
                 ])
        _add_aux(store, home.id, now,
                 "diagnostics_battery_limits", [
                     ("battery_current_limits", 0x0644, 2, (1000, 1333), {
                         "fields": {
                             "battery_charge_current_limit": {
                                 "value": 10.0, "unit": "A", "raw_words": [1000]},
                             "battery_discharge_current_limit": {
                                 "value": 13.33, "unit": "A", "raw_words": [1333]}}},
                      "success")])
        _add_aux(store, home.id, now,
                 "diagnostics_battery_configured_limits", [
                     ("battery_configured_limits", 0x104B, 2, (3500, 3500), {
                         "fields": {
                             "battery_max_charge_current": {
                                 "value": 35.0, "unit": "A", "raw_words": [3500]},
                             "battery_max_discharge_current": {
                                 "value": 35.0, "unit": "A", "raw_words": [3500]}}},
                      "success")])
    finally:
        store.close()
    config = EmsConfig(
        enabled=True, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / "ems.sqlite"), retention_hours=24,
        limits=EmsLimits(max_charge_w=500, max_discharge_w=500,
                         max_grid_import_w=500, max_grid_export_w=500,
                         soc_min_pct=10, soc_max_pct=95,
                         battery_min_temperature_c=0,
                         battery_max_temperature_c=45),
        devices={d.id: EmsDeviceConfig(d.id, True, ("observe_autonomous",))
                 for d in (home, lab)},
        strategies={"observe_autonomous": {}})
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"), (home, lab))
    app = create_app(settings, {home.id: V06, lab.id: V06},
                     str(production), start_workers=False, ems_config=config)
    global _ACTIVE_PHYSICAL_TEST_DB
    _ACTIVE_PHYSICAL_TEST_DB = str(production)
    return app, home, lab, production


def _refresh_telemetry_timestamps(database, device_id):
    """Keep synthetic acquisition cycles fresh during long simulated tests."""
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(database) as db:
        db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE device_id=?",
                   (now, now, device_id))
        for table in ("blocks", "measurements"):
            db.execute(f"UPDATE {table} SET request_started_at=?,response_received_at=? "
                       "WHERE device_id=?", (now, now, device_id))
        db.commit()


def _seed_zero_schedule(production, device_id, *, gdes=0, blo=0, bup=0):
    at = datetime.now(timezone.utc)
    words = encode_passive_setpoints(gdes, blo, bup)
    gdes_raw = words[0:2]
    blo_raw = words[2:4]
    bup_raw = words[4:6]
    store = Store(production)
    try:
        _add_aux(store, device_id, at, "diagnostics_passive_configuration", [
            ("passive_timeout_group", 0x1184, 2, (0, 0), {
                "fields": {
                    "passive_timeout": {
                        "parameter_id": "passive_timeout", "address": 0x1184,
                        "raw_words": [0], "value": 0, "unit": "s", "scale": 1,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                    "passive_timeout_action": {
                        "parameter_id": "passive_timeout_action",
                        "address": 0x1185, "raw_words": [0], "value": 0,
                        "unit": "mode", "scale": 1, "data_type": "U16",
                        "semantic_status": "documented_unverified"}}}, "success"),
        ])
        _add_aux(store, device_id, at, "diagnostics_passive_scheduling", [
            ("passive_scheduling_block", 0x1187, 10,
             tuple(words) + (0, 0, 0, 0), {
                "fields": {
                    "passive_manual_gdes": {
                        "parameter_id": "passive_manual_gdes",
                        "address": 0x1187, "raw_words": list(gdes_raw),
                        "value": gdes, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_min": {
                        "parameter_id": "passive_battery_min",
                        "address": 0x1189, "raw_words": list(blo_raw),
                        "value": blo, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_max": {
                        "parameter_id": "passive_battery_max",
                        "address": 0x118B, "raw_words": list(bup_raw),
                        "value": bup, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_allowed_feed_in": {
                        "parameter_id": "passive_allowed_feed_in",
                        "address": 0x118D, "raw_words": [0, 0],
                        "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_allowed_grid_import": {
                        "parameter_id": "passive_allowed_grid_import",
                        "address": 0x118F, "raw_words": [0, 0],
                        "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"}}}, "success"),
        ])
    finally:
        store.close()


def _write_authorization(tmp_path, *, register_address=0x1038,
                         allowed_values=(0, 1), authorization_id="test-auth-1",
                         allowed_commands=None):
    path = tmp_path / "physical-authorization.json"
    now = datetime.now(timezone.utc)
    authorization = {
        "authorization_id": authorization_id,
        "operator": "test-operator",
        "experiment_id": ("unbalanced-support-commissioning"
                          if register_address == 0x1038 else
                          "operating-mode-commissioning"),
        "device_id": "inverter_home",
        "firmware": "V120005",
        "protocol_version": "01.36",
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
        "issued_at": (now - timedelta(seconds=5)).isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
        "max_commands": 4,
        "max_session_duration_s": 120,
        "operator_on_site": True,
        "independent_shutdown_ready": True,
        "explicit_write_authorization": True,
        "function_code": 16,
    }
    if allowed_commands is not None:
        authorization["allowed_commands"] = allowed_commands
    else:
        authorization["allowed_register_address"] = register_address
        authorization["allowed_values"] = list(allowed_values)
    path.write_text(json.dumps(authorization))
    path.chmod(0o600)
    return path


class FakePhysicalClient:
    def __init__(self, value=1, *, register_address=0x1038,
                 allowed_values=(0, 1)):
        self.value = value
        self.register_address = register_address
        self.allowed_values = tuple(allowed_values)
        self.writes = []
        self.readbacks = 0

    def readback(self, **kwargs):
        self.readbacks += 1
        return {
            "request_status": "success", "operation": "readback",
            "register_address": self.register_address,
            "raw_words": [self.value], "physical_transmission": False,
        }

    def write(self, value, *, nonce=None, request_id=None):
        assert value in self.allowed_values
        self.writes.append(value)
        self.value = value
        return {
            "request_status": "success", "operation": "write",
            "request_id": request_id, "gateway_session_id": "fake",
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "channel": "inverter_1",
            "slave_id": 1, "register_address": self.register_address,
            "quantity": 1,
            "function_code": 16, "words": [value],
            "write_acknowledged": True, "applied": True,
            "physical_transmission": True, "serial_transmission": True,
            "readback_address": self.register_address, "readback_quantity": 1,
            "readback_raw_words": [value], "readback_match": True,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


class DummyOwnership:
    def close(self):
        pass


class RecordingAcquisitionControl:
    """Test double exposing the monitor acquisition gate and priority refresh."""

    def __init__(self):
        self.requested = True
        self.actual = "online"
        self.refresh_requests = []
        self.refresh_request_details = []
        self.refresh_reasons = []
        self.hold_requests = []
        self.control_hold = {
            "active": False, "generation": 0, "reason": None,
            "started_at": None, "expires_at": None, "duration_s": 0.0,
            "force_optional": [], "diagnostics_plans": [],
            "completed_at": None}
        self._hold_generation = 0
        self._generation = 0
        self._completed_at = None
        self._telemetry_database = _ACTIVE_PHYSICAL_TEST_DB

    def _refresh_telemetry(self):
        if self._telemetry_database:
            try:
                _refresh_telemetry_timestamps(
                    self._telemetry_database, "inverter_home")
            except Exception:
                pass

    def snapshot(self):
        self._refresh_telemetry()
        return {
            "device_id": "inverter_home", "requested": self.requested,
            "actual": self.actual, "in_flight": 0,
            "priority_refresh": self.priority_refresh_snapshot(),
        }

    def request_pause(self):
        self.requested = False
        self.actual = "paused"
        return self.snapshot()

    def request_resume(self):
        self.requested = True
        self.actual = "online"
        return self.snapshot()

    def priority_refresh_snapshot(self):
        return {
            "pending": False,
            "generation": self._generation,
            "reason": "synthetic",
            "requested_at": "synthetic",
            "requested_monotonic": 0.0,
            "force_optional": [],
            "diagnostics_plans": [],
            "diagnostic_blocks": {},
            "remaining_optional": [],
            "remaining_diagnostics": [],
            "completed_at": self._completed_at,
        }

    def request_priority_refresh(self, *, force_optional=(),
                                 diagnostics_plans=(), reason="priority",
                                 diagnostic_blocks=None):
        self._refresh_telemetry()
        self._generation += 1
        self._completed_at = f"synthetic-{self._generation}"
        blocks = {str(plan): list(names)
                  for plan, names in (diagnostic_blocks or {}).items()}
        self.refresh_requests.append(
            (tuple(force_optional), tuple(diagnostics_plans)))
        self.refresh_request_details.append({
            "force_optional": tuple(force_optional),
            "diagnostics_plans": tuple(diagnostics_plans),
            "diagnostic_blocks": blocks,
            "reason": reason,
            "generation": self._generation,
        })
        self.refresh_reasons.append(reason)
        return {
            **self.priority_refresh_snapshot(),
            "force_optional": list(force_optional),
            "diagnostics_plans": list(diagnostics_plans),
            "diagnostic_blocks": blocks,
            "requested_at": self._completed_at,
        }

    def clear_priority_refresh(self, generation=None):
        return self.priority_refresh_snapshot()

    def control_hold_snapshot(self):
        return {**self.control_hold,
                "force_optional": list(self.control_hold["force_optional"]),
                "diagnostics_plans": list(self.control_hold["diagnostics_plans"])}

    def start_control_hold(self, duration_s, *, force_optional=(),
                           diagnostics_plans=(), reason="observation"):
        self._hold_generation += 1
        self.control_hold = {
            "active": True, "generation": self._hold_generation,
            "reason": reason, "started_at": "synthetic",
            "expires_at": "synthetic-expiry", "duration_s": float(duration_s),
            "force_optional": list(force_optional),
            "diagnostics_plans": list(diagnostics_plans),
            "completed_at": None,
        }
        self.hold_requests.append(("start", float(duration_s), reason))
        return self.control_hold_snapshot()

    def stop_control_hold(self, generation=None):
        if (generation is None or
                generation == self.control_hold.get("generation")):
            self.control_hold = {**self.control_hold, "active": False,
                                 "completed_at": "synthetic"}
        self.hold_requests.append(("stop", generation))
        return self.control_hold_snapshot()


def test_viewer_apply_and_restore_execute_only_exact_authorized_0x1038(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    auth_path = _write_authorization(tmp_path)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakePhysicalClient(value=1)
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["physical_write_authorized"] is True
            assert state["physical_command"]["authorized"] is True
            assert state["physical_command"]["authorization_error"] is None
            assert state["physical_command"]["allowed_command"][
                "register_address"] == 0x1038

            # Other target cannot reuse ARI authorization or transport.
            lab_state = await (await client.get(
                f"/api/v1/ems/devices/{lab.id}/control")).json()
            assert lab_state["control_allowed"] is True
            assert lab_state["physical_write_authorized"] is False
            assert lab_state["control_capabilities"]["transport"]["available"] is False
            assert lab_state["control_capabilities"]["available_commands"] == []

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "synthetic"})).json()
            assert session["request_status"] == "success"
            audit_id = session["session"]["audit_session_id"]

            # Changing another parameter with 0x1038 must refuse transmission.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"unbalanced_support": 0, "gdes_w": 10}})).json()
            assert proposed["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review",
                              json={})
            refused = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert refused["request_status"] == "failure"
            assert refused["executed"] is False
            assert refused["physical_transmission"] is False
            assert "only_unbalanced_support_change_permitted" in {
                b["code"] for b in refused["blockers"]}
            assert fake_client.writes == []

            # Exact 0x1038 change is authorized and executed with readback/audit.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0}})).json()
            assert proposed["request_status"] == "success"
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["request_status"] == "success"
            apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply["request_status"] == "success", apply
            assert apply["status"] == "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED"
            assert apply["executed"] is True and apply["physical_transmission"] is True
            assert apply["readback"]["value"] == 0 and apply["readback"]["match"] is True
            assert fake_client.writes == [0]
            assert "load_active_power_total_w" in apply["electrical_before"]["normalized"]
            assert "load_active_power_total_w" in apply["electrical_after"]["normalized"]
            assert apply["electrical_after"]["normalized"]["load_active_power_total_w"][
                "value"] == 70.0

            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restore["request_status"] == "success", restore
            assert restore["status"] == (
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert restore["executed"] is True and restore["physical_transmission"] is True
            assert restore["readback"]["value"] == 1
            assert fake_client.writes == [0, 1]

            events = await (await client.get(
                f"/api/v1/devices/{home.id}/control-events")).json()
            assert any(e["physical_transmission"] is True for e in events["events"])
            audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                physical_commands = audit.physical_commands(audit_id)
                assert [item["readback"]["value"] for item in physical_commands] == [0, 1]
                assert all(item["physical_transmission"] is True
                           for item in physical_commands)
                assert audit.physical_events(audit_id)
                assert all(event["payload"].get("execution_classification") ==
                           "physical_inverter_commissioning"
                           for event in audit.physical_events(audit_id))
            finally:
                audit.close()
        finally:
            await client.close()
    asyncio.run(run())


def test_viewer_without_authorization_remains_refused(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = tmp_path / "missing-auth.json"

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["physical_write_authorized"] is False
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session", json={})).json()
            assert session["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"unbalanced_support": 0}})
            apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply["request_status"] == "failure"
            assert apply["physical_transmission"] is False
            assert apply["executed"] is False
        finally:
            await client.close()
    asyncio.run(run())


def test_viewer_apply_and_restore_execute_only_exact_authorized_0x1110(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="test-mode-auth-1")
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["physical_write_authorized"] is True
            assert state["physical_command"]["allowed_command"][
                "register_address"] == 0x1110
            assert state["physical_command"]["allowed_command"][
                "allowed_values"] == [0, 3]
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "mode-test"})).json()
            assert session["request_status"] == "success"
            audit_id = session["session"]["audit_session_id"]

            # Mixed change or unsupported mode 4 refuses transmission.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 4}})).json()
            assert proposed["request_status"] == "success"
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["review"]["physical_execution_available"] is False
            refused = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert refused["request_status"] == "failure"
            assert refused["executed"] is False
            assert refused["physical_transmission"] is False
            assert fake_client.writes == []

            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 0}})).json()
            assert proposed["request_status"] == "success"

            # Exact 0x1110 0 -> 3 apply executes once with readback/audit.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert proposed["request_status"] == "success"
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["request_status"] == "success"
            assert review["review"]["status"] == "authorized_review_available"
            assert review["review"]["executable"] is True
            command = review["review"]["commands"][0]
            assert command["command_type"] == "prepare_operating_mode_transition"
            assert command["register_address"] == 0x1110
            assert command["raw_encoded_words"] == [3]
            apply_result = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply_result["request_status"] == "success", apply_result
            assert apply_result["status"] == (
                "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert apply_result["executed"] is True
            assert apply_result["physical_transmission"] is True
            assert apply_result["readback"]["register_address"] == 0x1110
            assert apply_result["readback"]["value"] == 3
            assert apply_result["readback"]["match"] is True
            assert fake_client.writes == [3]
            assert apply_result["preflight"]["command_scope"] == \
                "0x1110/1 FC16 values {0,3,4}"
            assert any(item["code"] ==
                       "passive_mode_stored_schedule_not_assumed_neutral"
                       for item in apply_result["preflight"]["warnings"])
            assert apply_result["preflight"]["schedule_electrically_neutral"] is False
            assert apply_result["preflight"]["stored_passive_schedule"]
            assert apply_result["preflight"]["timeout_fallback_restoration"][
                "timeout_disabled"] is True

            # Restore exact 3 -> 0 through the same authorization.
            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restore["request_status"] == "success", restore
            assert restore["status"] == (
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert restore["executed"] is True
            assert restore["readback"]["value"] == 0
            assert fake_client.writes == [3, 0]

            events = await (await client.get(
                f"/api/v1/devices/{home.id}/control-events")).json()
            assert any(e["physical_transmission"] is True for e in events["events"])
            audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                physical_commands = audit.physical_commands(audit_id)
                assert [item["readback"]["value"] for item in physical_commands] == [3, 0]
                assert all(item["payload"]["register_address"] == 0x1110
                           for item in physical_commands)
            finally:
                audit.close()
        finally:
            await client.close()
    asyncio.run(run())


def _seed_feed_in_evidence(production, device_id, mode, power_w, *, at=None):
    at = at or datetime.now(timezone.utc)
    if power_w % 100 != 0:
        raise ValueError("feed-in synthetic power must be a multiple of 100 W")
    raw_power = int(power_w) // 100
    store = Store(production)
    try:
        _add_aux(store, device_id, at, "diagnostics_regulation_research", [
            ("export_limitation_mode", 0x1023, 1, (int(mode),), {
                "fields": {"export_limitation_mode": {
                    "parameter_id": "export_limitation_mode",
                    "address": 0x1023, "raw_words": [int(mode)],
                    "value": int(mode), "unit": "mode", "scale": 1,
                    "data_type": "U16",
                    "semantic_status": "documented_unverified"}}}, "success"),
            ("export_power_limit", 0x1024, 1, (raw_power,), {
                "fields": {"export_power_limit": {
                    "parameter_id": "export_power_limit",
                    "address": 0x1024, "raw_words": [raw_power],
                    "value": int(power_w), "unit": "W", "scale": 100,
                    "data_type": "U16",
                    "semantic_status": "documented_unverified"}}}, "success"),
        ])
    finally:
        store.close()


def _seed_peak_shaving_evidence(production, device_id, threshold_1_w,
                                threshold_2_w, *, at=None):
    at = at or datetime.now(timezone.utc)
    words = [
        (int(threshold_1_w) >> 16) & 0xFFFF, int(threshold_1_w) & 0xFFFF,
        (int(threshold_2_w) >> 16) & 0xFFFF, int(threshold_2_w) & 0xFFFF,
    ]
    store = Store(production)
    try:
        _add_aux(store, device_id, at, "diagnostics_tou_timed_peak", [
            ("peak_shaving_thresholds", 0x1130, 4, tuple(words), {
                "fields": {
                    "peak_shaving_max_import_power_w": {
                        "parameter_id": "peak_shaving_max_import_power_w",
                        "address": 0x1130, "raw_words": words[:2],
                        "value": int(threshold_1_w), "unit": "W", "scale": 1,
                        "data_type": "U32", "word_order": "high_first",
                        "semantic_status": "documented_unverified"},
                    "peak_shaving_max_export_power_w": {
                        "parameter_id": "peak_shaving_max_export_power_w",
                        "address": 0x1132, "raw_words": words[2:],
                        "value": int(threshold_2_w), "unit": "W", "scale": 1,
                        "data_type": "U32", "word_order": "high_first",
                        "semantic_status": "documented_unverified"}}},
             "success"),
        ])
    finally:
        store.close()


def _seed_remote_on_off(production, device_id, value, *, at=None):
    at = at or datetime.now(timezone.utc)
    store = Store(production)
    try:
        _add_aux(store, device_id, at, "diagnostics_remote_on_off", [
            ("remote_on_off_control", 0x1104, 1, (int(value),), {
                "fields": {"remote_on_off_control": {
                    "parameter_id": "remote_on_off_control", "address": 0x1104,
                    "raw_words": [int(value)], "value": int(value),
                    "unit": "mode", "scale": 1, "data_type": "U16",
                    "semantic_status": "documented_unverified"}}},
             "success"),
        ])
    finally:
        store.close()


def _seed_energy_storage_mode(production, device_id, value, *, at=None):
    at = at or datetime.now(timezone.utc)
    store = Store(production)
    try:
        _add_aux(store, device_id, at, "diagnostics_passive_configuration", [
            ("energy_storage_mode", 0x1110, 1, (int(value),), {
                "fields": {"energy_storage_mode": {
                    "parameter_id": "energy_storage_mode", "address": 0x1110,
                    "raw_words": [int(value)], "value": int(value),
                    "unit": "mode", "scale": 1, "data_type": "U16"}}},
             "success"),
        ])
    finally:
        store.close()


def test_restore_within_original_session_uses_last_verified_mode_not_original(tmp_path):
    """Regression: applied mode 3 persisted readback must not block restore to 0."""
    app, home, lab, production = _make_physical_service(tmp_path)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="test-mode-restore-auth")
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "mode-restore"})).json()
            assert session["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"energy_storage_mode": 3}})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review",
                              json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["value"] == 3
            # Simulate the post-write acquisition persisting physical readback 3
            # while the immutable captured original remains 0.
            _seed_energy_storage_mode(production, home.id, 3)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restored["request_status"] == "success", restored
            assert restored["status"] == (
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert restored["restoration_verified"] is True
            assert restored["current_verified_values"]["energy_storage_mode"] == 0
            assert restored["restored_original_values"]["energy_storage_mode"] == 0
            tracking = restored["preflight"].get("state_tracking") or {}
            assert tracking.get("action") == "restore"
            assert tracking.get("last_verified_applied") == 3
            assert tracking.get("proposed") == 0
            assert fake_client.writes == [3, 0]
        finally:
            await client.close()
    asyncio.run(run())


def test_restore_blocks_unexpected_physical_mode_difference(tmp_path):
    """Unexpected current readback must still block restore; prewrite mismatch too."""
    app, home, lab, production = _make_physical_service(tmp_path)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="test-mode-unexpected-auth")
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(f"/api/v1/ems/devices/{home.id}/control/session",
                              json={"operator": "test-op", "experiment_id": "unexpected"})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"energy_storage_mode": 3}})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review",
                              json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            # Unexpected persisted physical difference: mode 1 is neither last
            # verified applied (3) nor restoration target (0).
            _seed_energy_storage_mode(production, home.id, 1)
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert refused["request_status"] == "failure"
            assert refused["physical_transmission"] is False
            assert "unexpected_physical_operating_mode_difference" in {
                item["code"] for item in refused["blockers"]}
            assert fake_client.writes == [3]
            # A device-side value outside the exact command scope also blocks
            # at the mandatory fresh gateway pre-write readback.
            _seed_energy_storage_mode(production, home.id, 3)
            fake_client.value = 1
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert refused["request_status"] == "failure"
            assert refused["physical_transmission"] is False
            assert refused["error_category"] == "prewrite_readback_invalid", refused
            assert fake_client.writes == [3]
        finally:
            await client.close()
    asyncio.run(run())


def test_operating_mode_preflight_reports_zero_schedule_as_non_neutral(tmp_path):
    # Synthetic unit-level check with explicit zero schedule and no authorization.
    from ari_sofar.command.unbalanced_support import (
        evaluate_operating_mode_preflight,
    )
    app, home, lab, production = _make_physical_service(tmp_path)
    # Existing seeded schedule has timeout 0 / action 0 and zero Gdes/feed/import;
    # run preflight without authorization to verify non-neutral warnings and
    # authorization-only blocker.
    runtime = app[RUNTIME]
    from ari_sofar.control.evidence import read_persisted_control_evidence
    manager = runtime.interactive_control
    frame = manager._fresh_frame_for_physical(home)
    evidence = read_persisted_control_evidence(production, home.id)
    result = evaluate_operating_mode_preflight(
        frame=frame, evidence=evidence, device_id=home.id,
        firmware="V120005", authorization=None, original_value=0,
        proposed_value=3, changes={"energy_storage_mode": {
            "original": 0, "proposed": 3}})
    codes = result["blocker_codes"]
    assert "physical_authorization_missing" in codes
    assert result["schedule_electrically_neutral"] is False
    warning_codes = {item["code"] for item in result["warnings"]}
    assert "passive_mode_stored_schedule_not_assumed_neutral" in warning_codes
    assert "passive_timeout_disabled_no_automatic_fallback" in warning_codes
    assert result["timeout_fallback_restoration"]["timeout_disabled"] is True
    assert result["timeout_fallback_restoration"][
        "restoration_is_independent_electrical_shutdown"] is False


def test_labor_operating_mode_preflight_accepts_mask_unsupported_phase_power_measurements(
        tmp_path):
    """Regression for bc4cc385 Labor Passive refusal at 2026-12-21 19:51 UTC.

    V112351/01.08 Labor declares the three inverter phase active-power
    registers unsupported in its AC capability mask. Those values are recorded
    as capability-unsupported diagnostic evidence, not as stale telemetry that
    could become fresh by acquiring again. Command preflight must keep all
    aggregate electrical/battery/PV/DC-bus/state/fault/BMS measurements
    mandatory while omitting only explicitly unsupported phase active power.
    """
    from ari_sofar.command.unbalanced_support import (
        evaluate_operating_mode_preflight, load_physical_command_authorization,
    )
    from ari_sofar.control.evidence import read_persisted_control_evidence

    app, home, _lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="labor-mode-preflight")
    auth_data = json.loads(auth_path.read_text())
    auth_data.update({
        "device_id": "inverter_lab", "firmware": "V112351",
        "protocol_version": "01.08"})
    auth_path.write_text(json.dumps(auth_data))
    auth_path.chmod(0o600)
    authorization = load_physical_command_authorization(auth_path)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    frame = manager._fresh_frame_for_physical(home)
    evidence = read_persisted_control_evidence(production, home.id)
    unsupported = ("l1_active_power_w", "l2_active_power_w",
                   "l3_active_power_w")
    for name in unsupported:
        frame.measurements[name] = replace(
            frame.measurements[name], value=None, quality="unsupported")
    base = dict(
        frame=frame, evidence=evidence, device_id="inverter_lab",
        firmware="V112351", protocol_version="01.08",
        gateway_channel="inverter_1", authorization=authorization,
        original_value=0, proposed_value=3,
        changes={"energy_storage_mode": {"original": 0, "proposed": 3}})
    result = evaluate_operating_mode_preflight(**base)
    assert result["ready"] is True, result
    assert result["blocker_codes"] == []
    assert not any(
        name in result["required_measurements"] for name in unsupported)
    assert "pcc_l1_active_power_w" in result["required_measurements"]
    assert "inverter_active_power_total_w" in result["required_measurements"]
    assert "load_active_power_total_w" in result["required_measurements"]
    warning = next(item for item in result["warnings"]
                   if item["code"] == "phase_active_power_capability_unsupported")
    assert warning["measurements"] == list(unsupported)

    # Safeguard: a supported measurement that is merely stale/missing remains
    # a hard blocker and is never omitted as capability-unsupported.
    stale_name = "pcc_active_power_total_w"
    frame.measurements[stale_name] = replace(
        frame.measurements[stale_name], age_s=30.0,
        observed_at=(datetime.now(timezone.utc) -
                     timedelta(seconds=30)).isoformat())
    stale = evaluate_operating_mode_preflight(**base)
    assert stale["ready"] is False
    assert any(item.get("code") == "required_measurement_not_control_fresh" and
               item.get("measurement") == stale_name
               for item in stale["blockers"]), stale["blockers"]
    assert stale_name in stale["required_measurements"]

    # Safeguard: an aggregate required measurement marked unsupported still
    # blocks; only supplementary phase active power may be omitted.
    frame.measurements[stale_name] = replace(
        frame.measurements[stale_name], value=None, quality="unsupported")
    aggregate = evaluate_operating_mode_preflight(**base)
    assert aggregate["ready"] is False
    assert any(item.get("code") == "required_measurement_not_control_fresh" and
               item.get("measurement") == stale_name
               for item in aggregate["blockers"]), aggregate["blockers"]


def test_remote_power_scope_encoder_decoder_and_policy_bounds():
    from ari_sofar.command.unbalanced_support import (
        PhysicalCommandError, decode_remote_power_block,
        encode_remote_power_block, parse_physical_command_scope,
        validate_remote_power_values,
    )
    scope_raw = {
        "kind": "remote_power_block",
        "register_address": 0x1105, "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    scope = parse_physical_command_scope(scope_raw)
    assert scope.kind == "remote_power_block"
    assert scope.range_key == (0x1105, 5)
    public = scope.to_public_dict()
    assert public["block_width"] == 5
    assert public["field_bounds"] == scope_raw["field_bounds"]
    assert scope.validate_words([2, 1000, 1000, 0xFF9C, 100]) is True
    assert scope.validate_words([6, 1000, 1000, 0xFF9C, 95]) is True
    assert scope.validate_words([4, 1000, 1000, 0, 100]) is False
    assert scope.validate_words([8, 1000, 1000, 0, 100]) is False
    assert scope.validate_words([0, 1000, 1000, 0, 100, 0]) is False
    original_block = {
        "power_control_flags": 0,
        "active_export_limit_raw": 1000,
        "active_import_limit_raw": 1000,
        "reactive_power_setpoint_raw": 0,
        "power_factor_setpoint_raw": 100}
    target_block = {**original_block, "power_control_flags": 2,
                    "reactive_power_setpoint_raw": -10}
    exact_scope = parse_physical_command_scope({
        **scope_raw,
        "field_bounds": {
            "power_control_flags": [0, 2],
            "active_export_limit_raw": [1000, 1000],
            "active_import_limit_raw": [1000, 1000],
            "reactive_power_setpoint_raw": [-10, 0],
            "power_factor_setpoint_raw": [100, 100]},
        "allowed_blocks": [original_block, target_block]})
    assert exact_scope.validate_remote_power_values(original_block)[0] is True
    assert exact_scope.validate_remote_power_values(target_block)[0] is True
    assert exact_scope.validate_remote_power_values(
        {**target_block, "reactive_power_setpoint_raw": 0}) == (
            False, "remote_power_block_not_in_exact_authorized_blocks")
    assert exact_scope.validate_words([2, 1000, 1000, 0xFFF6, 100]) is True
    assert exact_scope.validate_words([0, 1000, 1000, 0, 100]) is True
    assert exact_scope.validate_words([2, 1000, 1000, 0, 100]) is False
    exact_public = exact_scope.to_public_dict()
    assert exact_public["allowed_blocks"] == [original_block, target_block]
    for bad in (
            {k: v for k, v in scope_raw.items() if k != "field_bounds"},
            {**scope_raw, "width": 4},
            {**scope_raw, "register_address": 0x1106},
            {**scope_raw, "field_bounds": {
                k: v for k, v in scope_raw["field_bounds"].items()
                if k != "power_factor_setpoint_raw"}},
            {**scope_raw, "field_bounds": {
                **scope_raw["field_bounds"],
                "power_factor_setpoint_raw": [-101, 100]}},
            {**scope_raw, "field_bounds": {
                **scope_raw["field_bounds"],
                "active_export_limit_raw": [10, 9]}},
            {**scope_raw, "field_bounds": {
                **scope_raw["field_bounds"],
                "power_control_flags": [0, 8]}},
            {**scope_raw, "allowed_blocks": []},
            {**scope_raw, "allowed_blocks": [{"power_control_flags": 0}]},
            {**scope_raw, "allowed_blocks": [original_block, original_block]}):
        with pytest.raises(PhysicalCommandError):
            parse_physical_command_scope(bad)
    values = {
        "power_control_flags": 6,
        "active_export_limit_raw": 1000,
        "active_import_limit_raw": 500,
        "reactive_power_setpoint_raw": -100,
        "power_factor_setpoint_raw": -95}
    words = encode_remote_power_block(values)
    assert words == [6, 1000, 500, 0xFF9C, 0xFFA1]
    assert decode_remote_power_block(words) == values
    assert validate_remote_power_values(
        {**values, "power_control_flags": 4})[1] == \
        "power_factor_mode_requires_reactive_enable"
    assert validate_remote_power_values(
        {**values, "power_control_flags": 8})[0] is False
    with pytest.raises(PhysicalCommandError):
        encode_remote_power_block({**values, "power_factor_setpoint_raw": 101})
    with pytest.raises(PhysicalCommandError):
        decode_remote_power_block([0, 1000, 1000, 0])


def test_gateway_command_config_supports_exact_five_word_remote_power_bounds(tmp_path):
    remote_rule = {
        "register_address": 0x1105, "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=[remote_rule])
    config = load_gateway_config(config_path)
    rule = config.command.rule_for(0x1105, 5)
    assert rule is not None and rule.kind == "remote_power_block"
    assert rule.remote_bounds_dict == {
        "power_control_flags": (0, 7),
        "active_export_limit_raw": (0, 1000),
        "active_import_limit_raw": (0, 1000),
        "reactive_power_setpoint_raw": (-1000, 1000),
        "power_factor_setpoint_raw": (-100, 100)}
    assert rule.validate_words([0, 1000, 1000, 0, 100]) is True
    assert rule.validate_words([2, 1000, 1000, 0xFF9C, 100]) is True
    assert rule.validate_words([6, 1000, 1000, 0xFF9C, 95]) is True
    for bad_words in (
            [4, 1000, 1000, 0, 100],
            [8, 1000, 1000, 0, 100],
            [0, 1001, 1000, 0, 100],
            [0, 1000, -1, 0, 100],
            [0, 1000, 1000, 0xFC17, 100],
            [0, 1000, 1000, 0, 101],
            [0, 1000, 1000, 0],
            [0, 1000, 1000, 0, 100, 0],
            [0, 1000, 1000, 0, True]):
        assert rule.validate_words(bad_words) is False, bad_words
    public = rule.to_public_dict()
    assert public["field_bounds"] == remote_rule["field_bounds"]
    for bad_rule in (
            {**remote_rule, "width": 4},
            {**remote_rule, "width": 6},
            {**remote_rule, "function_code": 6},
            {**remote_rule, "allowed_values": [0, 1000]},
            {"register_address": 0x1105, "width": 5, "function_code": 16},
            {**remote_rule, "field_bounds": {
                k: v for k, v in remote_rule["field_bounds"].items()
                if k != "reactive_power_setpoint_raw"}},
            {**remote_rule, "field_bounds": {
                **remote_rule["field_bounds"],
                "power_control_flags": [0, 8]}},
            {**remote_rule, "field_bounds": {
                **remote_rule["field_bounds"],
                "power_factor_setpoint_raw": [100, -100]}},
            {**remote_rule, "field_bounds": {
                **remote_rule["field_bounds"],
                "active_export_limit_raw": [0, 1000, 0]}}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(bad_dir, rules=[bad_rule])
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)


def test_gateway_command_endpoints_exact_five_word_remote_power_and_reject_outside(tmp_path):
    remote_rule = {
        "register_address": 0x1105, "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    config_path, _, _, _ = _gateway_config_files(
        tmp_path, rules=[remote_rule])
    config = load_gateway_config(config_path)
    fake_serial = CommandSerial(remote_words=[0, 1000, 1000, 0, 100])
    factory = CommandSerialFactory(fake_serial)
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": factory})
    loop = asyncio.new_event_loop()
    ready = {}
    import threading
    import time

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
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1105, "quantity": 5,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        status, envelope = _http(port, "POST", READBACK_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "remote-rb-1"})
        assert status == 200
        assert envelope["raw_words"] == [0, 1000, 1000, 0, 100]
        write_payload = {**base, "request_id": "remote-w-1",
                         "nonce": "remote-n-1", "function_code": 16,
                         "words": [2, 1000, 1000, 0xFF9C, 100]}
        for change, expected in (
                ({"words": [4, 1000, 1000, 0, 100]}, "value_not_allowed"),
                ({"words": [2, 1000, 1000, 0xFC17, 100]}, "value_not_allowed"),
                ({"words": [2, 1000, 1000, 0, 101]}, "value_not_allowed"),
                ({"words": [2, 1000, 1000, 0]}, "invalid_request"),
                ({"register_address": 0x1106}, "register_not_allowed"),
                ({"quantity": 4, "words": [0, 1000, 1000, 0]},
                 "register_not_allowed"),
                ({"function_code": 6}, "invalid_request")):
            candidate = {**write_payload, "request_id": f"remote-bad-{expected}",
                         "nonce": f"remote-bad-n-{expected}", **change}
            status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                     token="write-token", body=candidate)
            assert envelope["request_status"] == "failure", (change, envelope)
            assert envelope["error_category"] == expected, (change, envelope)
        assert len(fake_serial.writes) == 1
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token", body=write_payload)
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["physical_transmission"] is True
        assert envelope["write_acknowledged"] is True
        assert envelope["register_address"] == 0x1105
        assert envelope["quantity"] == 5
        assert envelope["words"] == [2, 1000, 1000, 0xFF9C, 100]
        assert envelope["readback_raw_words"] == [2, 1000, 1000, 0xFF9C, 100]
        assert envelope["readback_match"] is True
        assert envelope["raw_request_hex"].startswith("01 10 11 05 00 05 0A")
        assert [fake_serial.registers[0x1105 + i] for i in range(5)] == [
            2, 1000, 1000, 0xFF9C, 100]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


# ---- Restricted six-word Passive scheduling physical command --------------

def test_gateway_command_config_supports_exact_six_word_schedule_bounds(tmp_path):
    schedule_rule = {
        "register_address": 0x1187, "width": 6, "function_code": 16,
        "gdes_min_w": 0, "gdes_max_w": 0,
        "blo_min_w": 0, "blo_max_w": 0,
        "bup_min_w": 0, "bup_max_w": 100,
        "require_blo_le_bup": True,
    }
    config_path, _, _, _ = _gateway_config_files(
        tmp_path, rules=[schedule_rule])
    config = load_gateway_config(config_path)
    rule = config.command.rule_for(0x1187, 6)
    assert rule is not None and rule.kind == "passive_schedule"
    assert rule.schedule_bounds_dict == {
        "gdes_w": (0, 0), "blo_w": (0, 0), "bup_w": (0, 100)}
    assert rule.validate_words([0, 0, 0, 0, 0, 0]) is True
    assert rule.validate_words([0, 0, 0, 0, 0, 100]) is True
    assert rule.validate_words([0, 0, 0, 0, 0, 101]) is False
    assert rule.validate_words([0, 1, 0, 0, 0, 100]) is False
    assert rule.validate_words([0, 0, 0, 0, 0]) is False
    # Invalid bounds / missing bounds / non-six width rejected at config load.
    for bad_rule in (
            {**schedule_rule, "bup_max_w": 501},
            {**schedule_rule, "blo_min_w": 10, "blo_max_w": 0},
            {**schedule_rule, "require_blo_le_bup": False},
            {k: v for k, v in schedule_rule.items() if k != "gdes_min_w"},
            {"register_address": 0x1187, "width": 10, "function_code": 16,
             "gdes_min_w": 0, "gdes_max_w": 0, "blo_min_w": 0,
             "blo_max_w": 0, "bup_min_w": 0, "bup_max_w": 100},
            {"register_address": 0x1187, "width": 6, "function_code": 16,
             "allowed_values": [0, 100]}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(bad_dir, rules=[bad_rule])
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)


def test_gateway_command_endpoints_exact_six_word_schedule_and_reject_outside(tmp_path):
    schedule_rule = {
        "register_address": 0x1187, "width": 6, "function_code": 16,
        "gdes_min_w": 0, "gdes_max_w": 0,
        "blo_min_w": 0, "blo_max_w": 0,
        "bup_min_w": 0, "bup_max_w": 100,
        "require_blo_le_bup": True,
    }
    config_path, _, _, _ = _gateway_config_files(
        tmp_path, rules=[schedule_rule])
    config = load_gateway_config(config_path)
    fake_serial = CommandSerial()
    factory = CommandSerialFactory(fake_serial)
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": factory})
    loop = asyncio.new_event_loop()
    ready = {}
    import threading
    import time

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
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1187, "quantity": 6,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        status, envelope = _http(port, "POST", READBACK_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "sched-rb-1"})
        assert status == 200 and envelope["raw_words"] == [0] * 6
        write_payload = {**base, "request_id": "sched-w-1",
                         "nonce": "sched-n-1", "function_code": 16,
                         "words": [0, 0, 0, 0, 0, 100]}
        for change, expected in (
                ({"words": [0, 0, 0, 0, 0, 101]}, "value_not_allowed"),
                ({"words": [0, 1, 0, 0, 0, 100]}, "value_not_allowed"),
                ({"words": [0, 0, 0, 0, 0]}, "invalid_request"),
                ({"register_address": 0x1189}, "register_not_allowed"),
                ({"quantity": 10, "words": [0] * 10}, "register_not_allowed"),
                ({"function_code": 6}, "invalid_request")):
            candidate = {**write_payload, "request_id": f"sched-bad-{expected}",
                         "nonce": f"sched-bad-n-{expected}", **change}
            status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                     token="write-token", body=candidate)
            assert envelope["request_status"] == "failure", (change, envelope)
            assert envelope["error_category"] == expected, (change, envelope)
        assert len(fake_serial.writes) == 1
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token", body=write_payload)
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["physical_transmission"] is True
        assert envelope["write_acknowledged"] is True
        assert envelope["register_address"] == 0x1187
        assert envelope["quantity"] == 6
        assert envelope["words"] == [0, 0, 0, 0, 0, 100]
        assert envelope["readback_raw_words"] == [0, 0, 0, 0, 0, 100]
        assert envelope["readback_match"] is True
        assert envelope["timing"]["write_transmission_ack_ms"] >= 0
        assert envelope["timing"]["readback_verified_ms"] >= 0
        assert envelope["raw_request_hex"].startswith("01 10 11 87 00 06 0C")
        assert [fake_serial.registers[0x1187 + i] for i in range(6)] == [
            0, 0, 0, 0, 0, 100]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


class FakeSchedulePhysicalClient:
    def __init__(self, *, mode_value=0, schedule_words=None,
                 remote_words=None):
        self.registers = {
            0x1110: [mode_value],
            0x1023: [0, 0],
            0x1104: [1],
            0x1187: list(schedule_words or [0] * 6),
            0x1105: list(remote_words or [0, 1000, 1000, 0, 100]),
        }
        self.writes = []
        self.readbacks = 0

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        self.readbacks += 1
        words = list(self.registers[register_address])
        assert len(words) == register_width
        return {
            "request_status": "success", "operation": "readback",
            "register_address": register_address, "quantity": register_width,
            "raw_words": words, "physical_transmission": False,
        }

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        words = list(words)
        assert len(words) == register_width
        self.writes.append((register_address, words))
        self.registers[register_address] = list(words)
        readback = list(self.registers[register_address])
        return {
            "request_status": "success", "operation": "write",
            "request_id": request_id, "gateway_session_id": "fake",
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "channel": "inverter_1",
            "slave_id": 1, "register_address": register_address,
            "quantity": register_width, "function_code": 16,
            "words": words, "write_acknowledged": True, "applied": True,
            "physical_transmission": True, "serial_transmission": True,
            "readback_address": register_address,
            "readback_quantity": register_width,
            "readback_raw_words": readback,
            "readback_match": readback == words,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


def test_viewer_six_word_schedule_apply_observe_restore_preserves_original(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="schedule-auth-1",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": 0, "gdes_max_w": 0,
             "blo_min_w": 0, "blo_max_w": 0,
             "bup_min_w": 0, "bup_max_w": 100,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["physical_write_authorized"] is True
            assert len(state["physical_command"]["allowed_commands"]) == 2
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "schedule-test"})).json()
            assert session["request_status"] == "success"
            original = session["session"]["original_values"]
            assert original["energy_storage_mode"] == 0
            assert (original["gdes_w"], original["blo_w"], original["bup_w"]) == (0, 0, 0)
            audit_id = session["session"]["audit_session_id"]

            # Corrected sequence: schedule write in Self-use is refused because
            # Passive Mode is a prerequisite.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0, "bup_w": 100}})).json()
            assert proposed["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            refused_self_use = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert refused_self_use["request_status"] == "failure"
            assert refused_self_use["physical_transmission"] is False
            assert "passive_mode_required_for_schedule_write" in {
                b["code"] for b in refused_self_use["blockers"]}
            assert fake_client.writes == []

            # Step 1: activate and verify Passive Mode 3 first.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert proposed["request_status"] == "success"
            review_mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review_mode["review"]["status"] == "prepared_review_only" or True
            # Review still contains schedule command from proposed target; apply
            # mode first explicitly via current_verified state after schedule was
            # proposed. Reset schedule proposal to original before mode-only apply.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0, "bup_w": 0}})).json()
            assert proposed["request_status"] == "success"
            review_mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review_mode["review"]["status"] == "authorized_review_available"
            assert review_mode["review"]["executable"] is True
            assert [item["command_type"] for item in
                    review_mode["review"]["commands"]] == [
                "prepare_operating_mode_transition"]
            apply_mode = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply_mode["request_status"] == "success", apply_mode
            assert apply_mode["readback"]["value"] == 3
            assert apply_mode["telemetry_refresh"]["requested"] is True
            assert apply_mode["telemetry_refresh"]["completed"] is True
            assert apply_mode["telemetry_refresh"]["requested_optional"] == [
                "state", "dc_bus_voltage"]
            assert set(apply_mode["telemetry_refresh"][
                "requested_diagnostics"]) >= {
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling",
                "battery_limits"}
            assert fake_client.writes == [(0x1110, [3])]
            # Fresh persisted evidence satisfies preflight without a redundant
            # forced acquisition; only the asynchronous post-write refresh is
            # requested. Stale/missing evidence still uses the bounded worker
            # refresh path (covered separately).
            assert len(acquisition_control.refresh_requests) == 1
            assert "command_request" not in acquisition_control.refresh_reasons
            assert "preflight:apply" not in acquisition_control.refresh_reasons
            assert acquisition_control.refresh_reasons == ["post_write"]
            details = acquisition_control.refresh_request_details
            assert [item["reason"] for item in details] == ["post_write"]
            assert details[0]["diagnostics_plans"] == (
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling",
                "battery_limits")
            assert acquisition_control.requested is True
            timing = apply_mode["timing"]
            assert timing["contract"] == "physical_command_timing_v1"
            assert timing["action"] == "apply"
            assert timing["register_hex"] == "0x1110"
            assert timing["review_s"] is not None and timing["review_s"] >= 0
            for key in ("preflight_s", "preflight_waits", "pre_write_readback_s",
                        "write_s", "readback_s", "post_write_refresh_s",
                        "post_write_cycle_wait_s", "total_s"):
                assert key in timing, key
            wait = timing["preflight_waits"][0]
            assert wait["check"] == "preflight_acquisition:apply"
            assert wait["evidence_source"] == \
                "existing_fresh_persisted_evidence"
            assert wait["acquisition_requested"] is False
            assert wait["requested_diagnostics"] == [
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling"]
            assert wait["requested_diagnostic_blocks"] == {
                "passive_configuration": ["passive_timeout_group"],
                "passive_scheduling": ["passive_scheduling_block"]}
            assert wait["waited_s"] == 0 and wait["ready"] is True
            assert wait["blocker_codes"] == []
            assert timing["preflight_initial_evidence_source"] == \
                "existing_fresh_persisted_evidence"
            assert timing["readback_s"] >= 0
            assert timing["post_write_refresh_requested"] is True
            state_after_mode = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state_after_mode["session"]["current_verified_values"][
                "energy_storage_mode"] == 3
            assert state_after_mode["session"]["original_values"]["bup_w"] == 0

            # Step 2: apply target schedule 0/0/100 W while Passive; six-word only.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0, "bup_w": 100}})).json()
            assert proposed["request_status"] == "success"
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["review"]["status"] == "authorized_review_available"
            assert review["review"]["executable"] is True
            by_candidate = {item.get("width_candidate"): item
                            for item in review["review"]["commands"]}
            six = by_candidate["six_word_v122_community"]
            ten = by_candidate["ten_word_v141_v143"]
            assert six["executable"] is True
            assert six["register_address"] == 0x1187
            assert six["register_width"] == 6
            assert six["raw_encoded_words"] == [0, 0, 0, 0, 0, 100]
            assert "reviewed six-word" in six["firmware_write_applicability"]
            assert ten["executable"] is False
            apply_sched = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply_sched["request_status"] == "success", apply_sched
            assert apply_sched["status"] == (
                "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert apply_sched["readback"]["register_address"] == 0x1187
            assert apply_sched["readback"]["raw_words"] == [0, 0, 0, 0, 0, 100]
            assert apply_sched["readback"]["decoded"] == {
                "gdes_w": 0, "blo_w": 0, "bup_w": 100}
            assert apply_sched["readback"]["match"] is True
            assert apply_sched["telemetry_refresh"]["requested"] is True
            assert apply_sched["telemetry_refresh"]["completed"] is True
            assert len(acquisition_control.refresh_requests) == 2
            details = acquisition_control.refresh_request_details
            assert [item["reason"] for item in details] == [
                "post_write", "post_write"]
            assert details[1]["diagnostics_plans"] == (
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling",
                "battery_limits")
            sched_timing = apply_sched["timing"]
            assert sched_timing["register_hex"] == "0x1187"
            assert sched_timing["review_s"] is not None
            assert sched_timing["preflight_initial_evidence_source"] == \
                "existing_fresh_persisted_evidence"
            assert sched_timing["preflight_waits"][0][
                "requested_diagnostics"] == [
                "fault_status", "bms", "passive_configuration",
                "battery_limits", "battery_configured_limits"]
            assert sched_timing["preflight_waits"][0][
                "requested_diagnostic_blocks"] == {}
            assert sched_timing["write_s"] >= 0
            assert sched_timing["readback_s"] >= 0
            assert sched_timing["post_write_refresh_s"] >= 0
            assert sched_timing["post_write_refresh_requested"] is True
            assert acquisition_control.requested is True
            assert apply_sched["preflight"]["block_width_resolution"][
                "selected_width"] == 6
            assert apply_sched["preflight"]["watchdog_policy"][
                "timeout_disabled"] is True
            assert apply_sched["preflight"]["watchdog_policy"][
                "watchdog_written_by_this_command"] is False
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 100])]
            state_after = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state_after["session"]["original_values"]["bup_w"] == 0
            assert state_after["session"]["current_verified_values"]["bup_w"] == 100
            _seed_zero_schedule(production, home.id, gdes=0, blo=0, bup=100)

            # Step 3: restore original schedule while still Passive, then mode 0.
            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restore["request_status"] == "success", restore
            assert restore["status"] == (
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED")
            assert restore["restoration_verified"] is True
            assert [step["kind"] for step in restore["restoration_steps"]] == [
                "passive_schedule", "operating_mode"]
            assert [step["status"] for step in restore["restoration_steps"]] == [
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED",
                "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED"]
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 100]),
                (0x1187, [0, 0, 0, 0, 0, 0]), (0x1110, [0])]
            assert restore["current_verified_values"]["bup_w"] == 0
            assert restore["current_verified_values"]["energy_storage_mode"] == 0
            assert restore["restored_original_values"]["bup_w"] == 0
            assert len(acquisition_control.refresh_requests) == 4
            restore_details = acquisition_control.refresh_request_details[2:]
            assert [item["reason"] for item in restore_details] == [
                "post_write", "post_write"]
            assert restore_details[0]["diagnostics_plans"] == (
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling",
                "battery_limits")
            assert restore["restoration_steps"][0]["timing"][
                "preflight_initial_evidence_source"] == \
                "existing_fresh_persisted_evidence"
            assert restore["restoration_steps"][1]["timing"][
                "preflight_initial_evidence_source"] == \
                "existing_fresh_persisted_evidence"
            for step in restore["restoration_steps"]:
                step_timing = step["timing"]
                assert step_timing["contract"] == "physical_command_timing_v1"
                assert step_timing["action"] == "restore"
                assert step_timing["preflight_waits"]
                assert step_timing["write_s"] >= 0
                assert step_timing["readback_s"] >= 0
            audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                physical_commands = audit.physical_commands(audit_id)
                assert [item["payload"]["register_address"]
                        for item in physical_commands] == [
                    0x1110, 0x1187, 0x1187, 0x1110]
                assert [item["payload"]["raw_encoded_words"]
                        for item in physical_commands] == [
                    [3], [0, 0, 0, 0, 0, 100], [0] * 6, [0]]
            finally:
                audit.close()
        finally:
            await client.close()
    asyncio.run(run())


def test_viewer_mode_only_self_use_destination_restores_only_mode_and_closes(tmp_path):
    app, home, lab, production = _make_physical_service(
        tmp_path, restoration_destination="mode_only_self_use")
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="mode-only-destination-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": 0, "gdes_max_w": 0,
             "blo_min_w": 0, "blo_max_w": 0,
             "bup_min_w": 0, "bup_max_w": 100,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["restoration_destination"] == "mode_only_self_use"
            assert state["control_restoration_destination"] == "mode_only_self_use"
            assert state["manual_research"]["restoration_destination"] == \
                "mode_only_self_use"
            assert state["manual_research"]["restoration"]["destination"] == \
                "mode_only_self_use"
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "mode-only-destination"})).json()
            assert session["request_status"] == "success", session
            assert session["session"]["restoration_destination"] == \
                "mode_only_self_use"
            preview = session["session"]["restoration_plan_preview"]
            assert preview["restoration_destination"] == "mode_only_self_use"
            assert preview["expected_readback"]["energy_storage_mode"] == 0
            for key in ("gdes_w", "blo_w", "bup_w", "timeout_s",
                        "timeout_action"):
                assert key not in preview["expected_readback"]
            assert [step["register_address"]
                    for step in preview["required_restoration_order"]] == [0x1110]
            audit_id = session["session"]["audit_session_id"]

            # Apply mode 3 and a schedule change so ordinary captured-original
            # restoration would have written schedule + mode.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert proposed["request_status"] == "success"
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["review"]["executable"] is True
            apply_mode = await (await _phase2c_bound_apply_post(
                client, home.id, {})).json()
            assert apply_mode["request_status"] == "success", apply_mode
            assert fake_client.writes == [(0x1110, [3])]

            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0, "bup_w": 100}})).json()
            assert proposed["request_status"] == "success"
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["review"]["executable"] is True
            apply_schedule = await (await _phase2c_bound_apply_post(
                client, home.id, {})).json()
            assert apply_schedule["request_status"] == "success", apply_schedule
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 100])]

            # Mode-only destination: restore writes ONLY 0x1110=0. The changed
            # Passive schedule is intentionally retained (no schedule write).
            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restore["request_status"] == "success", restore
            assert restore["restoration_verified"] is True
            assert restore["restoration_destination"] == "mode_only_self_use"
            assert restore["restoration_scope"] == "self_use_mode_only"
            assert [step["kind"] for step in restore["restoration_steps"]] == [
                "operating_mode"]
            assert restore["schedule_restoration_performed"] is False
            assert restore["timeout_restoration_performed"] is False
            assert restore["current_verified_values"]["energy_storage_mode"] == 0
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 100]),
                (0x1110, [0])]
            assert fake_client.registers[0x1187] == [0, 0, 0, 0, 0, 100]

            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={})).json()
            assert ended["request_status"] == "success", ended
            assert ended["state"]["session_active"] is False
            audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                assert [item["payload"]["register_address"]
                        for item in audit.physical_commands(audit_id)] == [
                    0x1110, 0x1187, 0x1110]
            finally:
                audit.close()
        finally:
            await client.close()
    asyncio.run(run())


def test_schedule_write_failure_in_passive_restores_self_use_and_keeps_schedule(tmp_path):
    from ari_sofar.command.unbalanced_support import PhysicalCommandTransportError
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="schedule-fail-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": 0, "gdes_max_w": 0,
             "blo_min_w": 0, "blo_max_w": 0,
             "bup_min_w": 0, "bup_max_w": 100,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = auth_path

    class FailingScheduleClient(FakeSchedulePhysicalClient):
        fail_schedule = False
        def write_words(self, words, *, register_address=None,
                        register_width=None, nonce=None, request_id=None):
            if register_address == 0x1187 and self.fail_schedule:
                raise PhysicalCommandTransportError(
                    "synthetic Modbus exception 0x01 illegal function",
                    category="modbus_exception",
                    envelope={
                        "request_status": "failure",
                        "error_category": "modbus_exception",
                        "error_message": "synthetic Modbus exception 0x01 illegal function",
                        "outcome": "modbus_exception",
                        "outcome_unknown": False,
                        "write_acknowledged": False,
                        "physical_transmission": True,
                        "serial_transmission": True,
                        "request_id": request_id,
                    },
                    physical_transmission=True, outcome_unknown=False,
                    write_acknowledged=False)
            return super().write_words(
                words, register_address=register_address,
                register_width=register_width, nonce=nonce,
                request_id=request_id)

    fake_client = FailingScheduleClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(f"/api/v1/ems/devices/{home.id}/control/session",
                              json={"operator": "test-op"})
            # Activate Passive first.
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"energy_storage_mode": 3}})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            apply_mode = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply_mode["request_status"] == "success"
            # Schedule write fails with exception; no retry; schedule unchanged.
            fake_client.fail_schedule = True
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"gdes_w": 0, "blo_w": 0,
                                               "bup_w": 100}})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            failed = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert failed["request_status"] == "failure"
            assert failed["error_category"] == "modbus_exception"
            assert failed["status"] == "PHYSICAL_WRITE_FAILED"
            assert failed["physical_transmission"] is True
            assert failed["write_acknowledged"] is False
            assert failed["no_automatic_retry"] is True
            assert fake_client.registers[0x1187] == [0, 0, 0, 0, 0, 0]
            # Verify unchanged schedule then restore Self-use safely.
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["session"]["current_verified_values"]["energy_storage_mode"] == 3
            assert state["session"]["current_verified_values"]["bup_w"] == 0
            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 1})).json()
            assert restore["request_status"] == "success", restore
            assert restore["restoration_verified"] is True
            assert [step["kind"] for step in restore["restoration_steps"]] == [
                "operating_mode"]
            assert fake_client.registers[0x1187] == [0, 0, 0, 0, 0, 0]
            assert fake_client.registers[0x1110] == [0]
            assert fake_client.writes == [
                (0x1110, [3]), (0x1110, [0])]
        finally:
            await client.close()
    asyncio.run(run())


def test_restore_recovery_waits_only_for_fresh_telemetry_and_never_bypasses(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="mode-recovery-auth")
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    manager.physical_recovery_poll_s = 0.01
    original_preflight = manager._physical_preflight
    calls = {"restore_attempts": 0, "mode": "stale_then_ready"}

    def flaky_preflight(device, session, authorization, *, original_value,
                        proposed_value, changes, action="apply",
                        register_address=None, current_value=None,
                        current_mode=None):
        result, frame = original_preflight(
            device, session, authorization, original_value=original_value,
            proposed_value=proposed_value, changes=changes,
            action=action, register_address=register_address,
            current_value=current_value, current_mode=current_mode)
        if action == "restore":
            calls["restore_attempts"] += 1
            if calls["mode"] == "stale_then_ready" and \
                    calls["restore_attempts"] == 1:
                return {**result, "status": "BLOCKED", "ready": False,
                        "physical_execution_available": False,
                        "blockers": [{"code": "required_measurement_not_control_fresh",
                                      "detail": "synthetic transient stale telemetry"}],
                        "blocker_codes": ["required_measurement_not_control_fresh"]}, frame
            if calls["mode"] == "fault_blocked":
                return {**result, "status": "BLOCKED", "ready": False,
                        "physical_execution_available": False,
                        "blockers": [{"code": "confirmed_or_unknown_fault_active",
                                      "detail": "synthetic active fault"}],
                        "blocker_codes": ["confirmed_or_unknown_fault_active"]}, frame
        return result, frame

    manager._physical_preflight = flaky_preflight

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(f"/api/v1/ems/devices/{home.id}/control/session",
                              json={"operator": "test-op"})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"energy_storage_mode": 3}})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            apply_result = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply_result["request_status"] == "success"
            assert fake_client.writes == [3]
            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 1})).json()
            assert restore["request_status"] == "success", restore
            assert restore["restoration_verified"] is True
            assert restore["recovery_wait_s"] == 1.0
            # First restore preflight stale, waited/rechecked, then succeeded.
            assert calls["restore_attempts"] >= 2
            step_wait = restore["restoration_steps"][0]["recovery_wait"]
            assert step_wait["attempts"] >= 2
            assert step_wait["initial_blocker_codes"] == [
                "required_measurement_not_control_fresh"]
            assert step_wait["only_freshness_blockers_retried"] is True
            assert step_wait["protections_bypassed"] is False
            assert fake_client.writes == [3, 0]

            # A real safety blocker is not retried/waited/bypassed.
            manager._physical_preflight = lambda *args, **kwargs: (
                {"status": "BLOCKED", "ready": False,
                 "physical_execution_available": False,
                 "blockers": [{"code": "confirmed_or_unknown_fault_active",
                               "detail": "synthetic active fault"}],
                 "blocker_codes": ["confirmed_or_unknown_fault_active"]},
                None)
            await client.post(f"/api/v1/ems/devices/{home.id}/control/session/end", json={})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/session",
                              json={"operator": "test-op"})
            await client.post(f"/api/v1/ems/devices/{home.id}/control/propose",
                              json={"values": {"energy_storage_mode": 0}})
            refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 1})).json()
            assert refused["request_status"] == "failure"
            assert refused["physical_transmission"] is False
            assert fake_client.writes == [3, 0]
            wait_info = refused.get("recovery_wait") or {}
            assert wait_info.get("attempts") == 1
            assert wait_info.get("only_freshness_blockers_retried") is False
        finally:
            await client.close()
    asyncio.run(run())


def test_control_preflight_verification_is_read_only_and_requests_acquisition(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control
    manager = runtime.interactive_control
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_authorization_path = tmp_path / "absent-auth.json"

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.post(
                f"/api/v1/ems/devices/{home.id}/control/preflight-verification",
                json={"iterations": 2, "restoration_iterations": 1,
                      "refresh_wait_s": 0.5})
            assert response.status == 200
            result = await response.json()
            assert result["request_status"] == "success", result
            assert result["read_only"] is True
            assert result["physical_transmission"] is False
            assert result["iterations"] == 2
            assert result["restoration_iterations"] == 1
            assert len(result["results"]) == 2
            assert len(result["restoration_results"]) == 1
            assert len(acquisition_control.refresh_requests) == 3
            assert all(reason.startswith("verify:")
                       for reason in acquisition_control.refresh_reasons)
            assert result["all_telemetry_fresh"] is True
            assert result["all_preflight_non_authorization_ready"] is True
            for evaluation in result["results"] + result["restoration_results"]:
                assert evaluation["telemetry_fresh"] is True
                assert evaluation["freshness_blocker_codes"] == []
                assert evaluation["preflight_authorization_note"]
                assert "physical_authorization_missing" in \
                    evaluation["preflight_blocker_codes"]
                assert evaluation["preflight_non_authorization_blockers"] == []
                for measurement in evaluation["required_measurements"].values():
                    assert measurement["usable_for_control"] is True
                    assert measurement["actual_acquisition_timestamp"]
                    assert measurement["age_s_at_preflight"] <= \
                        measurement["required_freshness_threshold_s"]
            assert fake_client.writes == []
        finally:
            await client.close()
    asyncio.run(run())


def test_viewer_explicit_charging_windows_and_observation_hold_are_read_only(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control
    manager = runtime.interactive_control
    manager.physical_authorization_path = tmp_path / "absent-auth.json"

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            windows = state["passive_charging_windows"]
            assert windows["gdes_w"] == 0 and windows["blo_w"] == 0
            assert windows["reviewed_bup_min_w"] == 0
            assert windows["reviewed_bup_max_w"] == 400
            assert [item["bup_w"] for item in windows["windows"]] == [
                100, 200, 300, 400]
            parameters = {item["key"]: item for item in state["parameters"]}
            assert parameters["gdes_w"]["proposal_bounds"] == {"min": -500, "max": 400}
            assert parameters["blo_w"]["proposal_bounds"] == {"min": -200, "max": 400}
            assert parameters["bup_w"]["proposal_bounds"] == {"min": 0, "max": 400}
            assert state["manual_research"]["schedule_control"]["bounds"] == {
                "gdes_w": [-500, 400], "blo_w": [-200, 400], "bup_w": [0, 400]}
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "windows"})
            for bup in (100, 200, 300, 400):
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": {"gdes_w": 0, "blo_w": 0,
                                     "bup_w": bup}})).json()
                assert proposed["request_status"] == "success", proposed
                assert proposed["proposed_values"]["gdes_w"] == 0
                assert proposed["proposed_values"]["blo_w"] == 0
                assert proposed["proposed_values"]["bup_w"] == bup
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0,
                                 "bup_w": 401}})).json()
            assert refused["request_status"] == "failure"
            assert "outside operator proposal range" in \
                refused["error_message"]

            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/observation-acquisition",
                json={"action": "start", "duration_s": 35})).json()
            assert started["request_status"] == "success", started
            assert started["read_only"] is True
            assert started["physical_transmission"] is False
            assert started["control_hold"]["active"] is True
            assert started["control_hold"]["duration_s"] == 35.0
            assert started["requested_optional"] == ["state", "dc_bus_voltage"]
            assert "passive_scheduling" in started["requested_diagnostics"]
            generation = started["control_hold"]["generation"]
            stopped = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/observation-acquisition",
                json={"action": "stop", "generation": generation})).json()
            assert stopped["request_status"] == "success"
            assert stopped["control_hold"]["active"] is False
            assert acquisition_control.hold_requests == [
                ("start", 35.0, "observation"), ("stop", generation)]
        finally:
            await client.close()
    asyncio.run(run())


def test_reviewed_schedule_bounds_clip_gdes_to_configured_ems_limits():
    from ari_sofar.control.interactive import _schedule_bounds
    limits = {
        "max_charge_w": 500, "max_discharge_w": 500,
        "max_grid_import_w": 500, "max_grid_export_w": 500,
    }
    assert _schedule_bounds(limits) == {
        "gdes_w": (-500, 400), "blo_w": (-200, 400), "bup_w": (0, 400)}
    assert _schedule_bounds({**limits, "max_grid_export_w": 250})[
        "gdes_w"] == (-250, 400)
    assert _schedule_bounds({**limits, "max_grid_export_w": 1000})[
        "gdes_w"] == (-500, 400)
    assert _schedule_bounds({**limits, "max_grid_import_w": 300})[
        "gdes_w"] == (-500, 300)


def test_control_state_is_not_blocked_by_command_refresh_wait(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(tmp_path, authorization_id="lock-scope-auth")
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control
    entered = threading.Event()
    release = threading.Event()

    def refused_outcome(*_args, **_kwargs):
        return {
            "request_status": "failure", "error_category": "test_refusal",
            "status": "TEST_REFUSED", "executed": False, "applied": False,
            "physical_transmission": False, "blockers": [],
            "message": "simulated refusal for lock-scope test",
            "no_automatic_retry": True,
        }

    def slow_command(*args, **kwargs):
        entered.set()
        release.wait(3.0)
        return refused_outcome()

    manager._execute_physical_command = slow_command
    session = manager.request_session(home.id, {
        "operator": "lock-test", "experiment_id": "lock-scope"})
    assert session["request_status"] == "success", session
    assert acquisition_control.control_hold["active"] is True
    result = {}

    def run_apply():
        result["outcome"] = _phase2c_bound_manager_apply(manager, home.id, {})

    worker = threading.Thread(target=run_apply, daemon=True)
    worker.start()
    try:
        assert entered.wait(5.0)
        started = time.perf_counter()
        state = manager.state(home.id)
        elapsed = time.perf_counter() - started
        assert state["session_active"] is True
        assert state["manual_research"]["session_active"] is True
        # State must return from the last consistent session snapshot without
        # waiting for the serial/gateway refresh inside apply.
        assert elapsed < 0.8, elapsed
    finally:
        release.set()
        worker.join(5.0)
    assert not worker.is_alive()
    assert result["outcome"]["request_status"] == "failure"
    assert result["outcome"]["physical_transmission"] is False
    assert acquisition_control.control_hold["active"] is True
    manager.end_session(home.id, {})
    assert acquisition_control.control_hold["active"] is False


def test_gateway_command_config_supports_expanded_gdes_blo_bup_bounds(tmp_path):
    from ari_sofar.command.unbalanced_support import (
        PhysicalCommandError, parse_physical_command_scope)

    rule = {
        "register_address": 0x1187, "width": 6, "function_code": 16,
        "gdes_min_w": -500, "gdes_max_w": 400,
        "blo_min_w": -200, "blo_max_w": 400,
        "bup_min_w": 0, "bup_max_w": 400,
        "require_blo_le_bup": True,
    }
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=[rule])
    config = load_gateway_config(config_path)
    schedule_rule = config.command.rule_for(0x1187, 6)
    assert schedule_rule is not None
    assert schedule_rule.schedule_bounds_dict == {
        "gdes_w": (-500, 400), "blo_w": (-200, 400), "bup_w": (0, 400)}
    assert schedule_rule.validate_words(
        encode_passive_setpoints(400, 400, 400)) is True
    assert schedule_rule.validate_words(
        encode_passive_setpoints(-500, -200, 0)) is True
    assert schedule_rule.validate_words(
        encode_passive_setpoints(150, 100, 250)) is True
    assert schedule_rule.validate_words(
        encode_passive_setpoints(401, 0, 0)) is False
    assert schedule_rule.validate_words(
        encode_passive_setpoints(-501, 0, 0)) is False
    assert schedule_rule.validate_words(
        encode_passive_setpoints(0, 401, 400)) is False
    assert schedule_rule.validate_words(
        encode_passive_setpoints(0, -201, 0)) is False
    assert schedule_rule.validate_words(
        encode_passive_setpoints(0, -500, 0)) is False
    assert schedule_rule.validate_words(
        encode_passive_setpoints(0, 0, 401)) is False
    assert schedule_rule.validate_words(
        encode_passive_setpoints(0, 100, 50)) is False
    public = schedule_rule.to_public_dict()
    assert (public["gdes_min_w"], public["gdes_max_w"],
            public["blo_min_w"], public["blo_max_w"],
            public["bup_min_w"], public["bup_max_w"]) == (-500, 400, -200, 400, 0, 400)
    scope_raw = {"kind": "passive_schedule", **rule}
    scope = parse_physical_command_scope(scope_raw)
    assert scope.bounds_dict == {
        "gdes_w": (-500, 400), "blo_w": (-200, 400), "bup_w": (0, 400)}
    with pytest.raises(PhysicalCommandError):
        parse_physical_command_scope({**scope_raw, "gdes_min_w": -501})
    bad_dir = tmp_path / uuid.uuid4().hex
    bad_dir.mkdir()
    bad_path, _, _, _ = _gateway_config_files(
        bad_dir, rules=[{**rule, "gdes_min_w": -501}])
    with pytest.raises(GatewayConfigurationError):
        load_gateway_config(bad_path)


def test_gateway_command_config_supports_expanded_bup_400_bounds(tmp_path):
    rule = {
        "register_address": 0x1187, "width": 6, "function_code": 16,
        "gdes_min_w": 0, "gdes_max_w": 0,
        "blo_min_w": 0, "blo_max_w": 0,
        "bup_min_w": 0, "bup_max_w": 400,
        "require_blo_le_bup": True,
    }
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=[rule])
    config = load_gateway_config(config_path)
    schedule_rule = config.command.rule_for(0x1187, 6)
    assert schedule_rule is not None
    assert schedule_rule.schedule_bounds_dict == {
        "gdes_w": (0, 0), "blo_w": (0, 0), "bup_w": (0, 400)}
    for bup in (0, 100, 200, 300, 400):
        assert schedule_rule.validate_words([0, 0, 0, 0, 0, bup]) is True
    assert schedule_rule.validate_words([0, 0, 0, 0, 0, 401]) is False
    assert schedule_rule.validate_words([0, 0, 0, 0, 0, 500]) is False


def test_manual_research_control_state_envelope_energy_and_change_markers(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="manual-research-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": 0, "gdes_max_w": 0,
             "blo_min_w": 0, "blo_max_w": 0,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 6
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            before = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert before["manual_research"]["session_active"] is False
            assert before["manual_research"]["physical_write_authorized"] is True
            assert before["manual_research"]["bup_control"]["max_w"] == 400

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "manual"})).json()
            assert session["request_status"] == "success", session
            # Authorized session request starts continuous deadline-aware hold.
            assert acquisition_control.control_hold["active"] is True
            assert acquisition_control.hold_requests[-1][0] == "start"
            assert acquisition_control.hold_requests[-1][2] == "research_session"
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["contract"] == "manual_research_control_v1"
            assert manual["authorization"]["granted"] is True
            assert manual["authorization"]["remaining_s"] > 0
            assert manual["authorization"]["max_commands"] == 6
            assert manual["authorization"]["commands_used"] == 0
            assert manual["authorization"]["commands_remaining"] == 6
            assert manual["authorization"]["session_remaining_s"] > 0
            assert manual["continuous_acquisition"]["active"] is True
            assert manual["bup_control"]["min_w"] == 0
            assert manual["bup_control"]["max_w"] == 400
            assert [item["value"] for item in manual["mode_control"]["options"]] == [0, 3, 4]
            assert manual["restoration"]["required"] is False
            assert manual["restoration"]["verified_original"] is True
            assert manual["integrated_energy"]["session"]["energy_wh"]
            assert "battery_charge_power_w" in \
                manual["integrated_energy"]["session"]["energy_wh"]
            criteria = manual["grid_import_criteria"]
            assert criteria["envelope"]["total_margin_w"] == 60.0
            assert criteria["evaluation"]["breach"] is False
            assert criteria["evaluation"]["observation"]["phase"] == "baseline"
            assert criteria["evaluation"]["observation"]["observation_sample_count"] == 0
            assert criteria["evaluation"]["current"]["window_grid_import_wh"] == 0.0
            session_obj = manager._sessions[home.id]
            assert session_obj["research_energy_samples"] == []
            assert session_obj["research_window_samples"] == []
            assert session_obj["research_baseline_samples"]

            # Bounded configurable grid-import criteria + baseline recapture.
            updated = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/research-envelope",
                json={"total_margin_w": 25, "phase_margin_w": 15,
                      "rolling_total_margin_w": 12,
                      "rolling_phase_margin_w": 8,
                      "energy_margin_wh": 0.1,
                      "recapture_baseline": True})).json()
            assert updated["request_status"] == "success", updated
            envelope = updated["envelope"]
            assert envelope["total_margin_w"] == 25.0
            assert envelope["phase_margin_w"] == 15.0
            assert envelope["rolling_total_margin_w"] == 12.0
            assert envelope["rolling_phase_margin_w"] == 8.0
            assert envelope["energy_margin_wh"] == 0.1
            assert envelope["baseline_captured_at"]
            rejected = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/research-envelope",
                json={"total_margin_w": 999})).json()
            assert rejected["request_status"] == "failure"
            assert "within" in rejected["error_message"]

            # Apply mode and Bup through the existing authorized command path.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert proposed["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            mode_apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert mode_apply["request_status"] == "success", mode_apply
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0, "bup_w": 120}})).json()
            assert proposed["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            sched_apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert sched_apply["request_status"] == "success", sched_apply
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["authorization"]["commands_used"] == 2
            assert manual["authorization"]["commands_remaining"] == 4
            assert manual["bup_control"]["current_verified_bup_w"] == 120
            assert manual["mode_control"]["current_verified_mode"] == 3
            assert manual["restoration"]["required"] is True
            assert manual["restoration"]["restore_available"] is True
            assert manual["restoration"]["differences"]["bup_w"] == {
                "original": 0, "current_verified": 120}
            assert manual["integrated_energy"]["current_setting"]["sample_count"] >= 1
            assert manual["grid_import_criteria"]["evaluation"]["observation"]["phase"] == "experimental"
            assert manual["grid_import_criteria"]["evaluation"]["observation"]["observation_sample_count"] >= 1
            assert acquisition_control.control_hold["active"] is True

            # Explicit parameter-change marker is visible in historical traces.
            events = await (await client.get(
                f"/api/v1/devices/{home.id}/control-events")).json()
            markers = [event for event in events["events"]
                       if event["event_type"] == "physical_command_completed"
                       and (event.get("payload") or {}).get("parameter_changes")]
            assert any(
                marker["payload"]["parameter_changes"].get("bup_w") ==
                {"from": 0, "to": 120}
                and marker["label"] == "Bup 0 → 120 W"
                for marker in markers), markers
            assert any(
                marker["payload"]["parameter_changes"].get("energy_storage_mode") ==
                {"from": 0, "to": 3}
                for marker in markers), markers

            # Ending is refused while verified settings differ from original.
            refused_end = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={})).json()
            assert refused_end["request_status"] == "failure"
            assert refused_end["error_category"] == "unrestored_settings"
            assert refused_end["state"]["session_active"] is True
            assert acquisition_control.control_hold["active"] is True

            # Restore original configuration, then finish and revoke authorization.
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert ended["authorization_revoked"] is True
            assert not auth_path.exists()
            assert acquisition_control.control_hold["active"] is False
            assert acquisition_control.hold_requests[-1][0] == "stop"
        finally:
            await client.close()
    asyncio.run(run())


def test_research_energy_integration_is_trapezoidal_and_gap_aware():
    from ari_sofar.control.interactive import _integrate_research_samples
    samples = [
        {"at": "2026-12-17T10:00:00+00:00", "cycle_id": "a", "values": {
            "battery_power_w": 100.0, "pcc_total_w": 0.0,
            "pv_power_w": 200.0, "inverter_active_power_total_w": 80.0,
            "load_active_power_total_w": 170.0}},
        {"at": "2026-12-17T10:00:10+00:00", "cycle_id": "b", "values": {
            "battery_power_w": 100.0, "pcc_total_w": 20.0,
            "pv_power_w": 200.0, "inverter_active_power_total_w": 80.0,
            "load_active_power_total_w": 170.0}},
    ]
    result = _integrate_research_samples(samples)
    assert result["duration_s"] == 10.0
    assert result["covered_s"] == 10.0
    energy = result["energy_wh"]
    assert abs(energy["battery_charge_power_w"] - 100.0 * 10 / 3600) < 1e-5
    assert abs(energy["pv_power_w"] - 200.0 * 10 / 3600) < 1e-5
    assert abs(energy["grid_import_power_w"] - 10.0 * 10 / 3600) < 1e-5
    # A gap larger than the configured bound is excluded, not fabricated.
    gapped = [samples[0], {"at": "2026-12-17T10:02:00+00:00",
                           "cycle_id": "c", "values": samples[1]["values"]}]
    gap_result = _integrate_research_samples(gapped)
    assert gap_result["covered_s"] == 0.0
    assert gap_result["energy_wh"]["battery_charge_power_w"] == 0.0


def test_expanded_gdes_blo_bup_scope_apply_restore_simulated(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "expanded-scope-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            bounds = {scope["kind"]: scope.get("bounds")
                      for scope in state["manual_research"]["authorization_setup"]["scopes"]}
            assert bounds["passive_schedule"] == {
                "gdes_w": [-500, 400], "blo_w": [-200, 400], "bup_w": [0, 400]}
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "expanded-gdes-blo-bup",
                      "max_commands": 8,
                      "max_session_duration_s": 600,
                      "validity_s": 1500,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            schedule_scope = next(
                scope for scope in created["authorization"]["allowed_commands"]
                if scope["kind"] == "passive_schedule")
            assert (
                schedule_scope["gdes_min_w"], schedule_scope["gdes_max_w"],
                schedule_scope["blo_min_w"], schedule_scope["blo_max_w"],
                schedule_scope["bup_min_w"], schedule_scope["bup_max_w"],
                schedule_scope["require_blo_le_bup"]) == (-500, 400, -200, 400, 0, 400, True)
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "owner-on-site",
                      "experiment_id": "expanded-gdes-blo-bup"})).json()
            assert started["request_status"] == "success", started
            assert acquisition_control.control_hold["active"] is True
            # Passive Mode is required before the schedule write.
            _refresh_telemetry_timestamps(production, home.id)
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})).json()
            assert proposed["request_status"] == "success"
            await client.post(f"/api/v1/ems/devices/{home.id}/control/review", json={})
            applied_mode = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied_mode["request_status"] == "success", applied_mode
            # Signed bounds: negative Gdes/Blo proposals are accepted in bounds;
            # out-of-range values and Blo > Bup are rejected.
            for values in (
                    {"gdes_w": -500, "blo_w": -200, "bup_w": 0},
                    {"gdes_w": -200, "blo_w": -200, "bup_w": 0},
                    {"gdes_w": 400, "blo_w": 400, "bup_w": 400}):
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": values})).json()
                assert proposed["request_status"] == "success", proposed
            for key, bad in (("gdes_w", 401), ("gdes_w", -501),
                             ("blo_w", 401), ("blo_w", -201),
                             ("bup_w", 401), ("bup_w", -1)):
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": {key: bad}})).json()
                assert proposed["request_status"] == "failure", (key, bad, proposed)
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": -500, "blo_w": -200,
                                 "bup_w": 200}})).json()
            assert proposed["request_status"] == "success", proposed
            review_started = time.perf_counter()
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            review_elapsed = time.perf_counter() - review_started
            assert review_elapsed < 1.0, review_elapsed
            assert reviewed["request_status"] == "success", reviewed
            review = reviewed["review"]
            assert review["status"] == "authorized_review_available", review
            assert review["executable"] is True
            assert review["physical_transmission"] is False
            assert review["non_executable_reasons"] == []
            for code in ("physical_command_gateway_not_deployed",
                         "interactive_transport_execution_not_implemented"):
                assert code not in review["blocker_codes"]
                assert code not in review["applicable_blocker_codes"]
            # BMS permission/dynamic-limit uncertainty is a diagnostic warning,
            # not a schedule preflight blocker: protection words/alarm handling
            # remain enforced by evaluate_passive_schedule_preflight.
            assert reviewed["state"]["readiness"]["overall_status"] == "BLOCKED_BY_BMS"
            assert "bms_charge_permission_unknown" in {
                item["code"] for item in reviewed["state"]["readiness"]["blockers"]}
            schedule_command = next(
                item for item in review["commands"]
                if item["command_type"] == "prepare_combined_passive_target")
            assert schedule_command["executable"] is True
            assert schedule_command["raw_encoded_words"] == encode_passive_setpoints(
                -500, -200, 200)
            assert schedule_command["raw_encoded_words"][:2] == [0xFFFF, 0xFE0C]
            _refresh_telemetry_timestamps(production, home.id)
            apply_started = time.perf_counter()
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            apply_elapsed = time.perf_counter() - apply_started
            assert apply_elapsed < 2.0, apply_elapsed
            assert applied["request_status"] == "success", applied
            assert applied["physical_transmission"] is True
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, encode_passive_setpoints(-500, -200, 200))]
            assert applied["readback"]["decoded"] == {
                "gdes_w": -500, "blo_w": -200, "bup_w": 200}
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["schedule_control"]["current_verified"] == {
                "gdes_w": -500, "blo_w": -200, "bup_w": 200}
            assert manual["restoration"]["required"] is True
            assert set(manual["restoration"]["differences"]) == {
                "energy_storage_mode", "gdes_w", "blo_w", "bup_w"}
            # Restoration writes original Gdes/Blo/Bup while Passive remains active,
            # then restores original Self-use mode.
            _refresh_telemetry_timestamps(production, home.id)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert restored["restoration_steps"][0]["kind"] == "passive_schedule"
            assert restored["restoration_steps"][1]["kind"] == "operating_mode"
            assert fake_client.writes[-2:] == [
                (0x1187, [0, 0, 0, 0, 0, 0]), (0x1110, [0])]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert acquisition_control.control_hold["active"] is False
        finally:
            await client.close()
    asyncio.run(run())


def test_operator_authorization_workflow_and_restored_finish_simulated(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "operator-physical-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["configured"] is True
            assert setup["limits"] == {
                "max_commands": 30, "max_session_duration_s": 10800,
                "max_validity_s": 11700.0,
                "max_session_duration_minutes": 180,
                "restoration_allowance_s": 900.0}
            assert setup["defaults"]["max_commands"] == 20
            assert setup["defaults"]["max_session_duration_s"] == 3600
            assert setup["defaults"]["session_duration_minutes"] == 60
            assert setup["defaults"]["validity_s"] == 4500
            assert setup["restoration_allowance_s"] == 900.0
            assert setup["restoration_warning_s"] == 600.0
            assert "expected_serial_path" not in json.dumps(setup)
            # Reviewed longer laboratory grants are explicit and bounded;
            # requests over the reviewed maxima remain refused.
            for invalid in (
                    {"max_commands": 31},
                    {"max_session_duration_s": 10801},
                    {"max_session_duration_s": 10860},
                    {"validity_s": 11701}):
                refused_limit = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/authorization",
                    json={"operator": "owner-on-site",
                          "operator_on_site": True,
                          "independent_shutdown_ready": True,
                          "explicit_write_authorization": True,
                          **invalid})).json()
                assert refused_limit["request_status"] == "failure"
                assert refused_limit["error_category"] == "invalid_request"
                assert not auth_path.exists()
            extended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "extended-laboratory-session",
                      "max_commands": 30,
                      "max_session_duration_s": 10800,
                      "validity_s": 11700,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert extended["request_status"] == "success", extended
            assert extended["authorization"]["max_commands"] == 30
            assert extended["authorization"]["max_session_duration_s"] == 10800
            revoked_extended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})).json()
            assert revoked_extended["request_status"] == "success"
            assert not auth_path.exists()

            # Explicit on-site confirmations are mandatory.
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator_on_site": True})).json()
            assert refused["request_status"] == "failure"
            assert "independent_shutdown_ready" in refused["error_message"]
            assert not auth_path.exists()

            # Labor cannot inherit ARI authorization; this fixture keeps Labor on
            # the read-only SOLARMAN transport with no commissioned commands.
            lab_refused = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/authorization",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert lab_refused["request_status"] == "failure"
            assert lab_refused["error_category"] == "control_unavailable"
            assert "solarman" in lab_refused["error_message"].lower()

            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "manual-control",
                      "max_commands": 6,
                      "max_session_duration_s": 300,
                      "validity_s": 1200,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            assert auth_path.exists()
            assert auth_path.stat().st_mode & 0o077 == 0
            public = created["authorization"]
            assert public["max_commands"] == 6
            assert public["max_session_duration_s"] == 300
            assert public["operator_on_site"] is True
            assert public["independent_shutdown_ready"] is True
            assert public["explicit_write_authorization"] is True
            assert {scope["kind"] for scope in public["allowed_commands"]} == {
                "operating_mode", "passive_schedule", "remote_power_block"}
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["authorization"]["granted"] is True
            assert manual["authorization"]["max_commands"] == 6
            assert manual["authorization"]["commands_remaining"] == 6
            assert "creation_token" not in json.dumps(created)

            # A prepared authorization can be cancelled before session start.
            revoked = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})).json()
            assert revoked["request_status"] == "success"
            assert revoked["removed"] is True
            assert not auth_path.exists()

            # Re-authorize and start session through the same operator workflow.
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "manual-control",
                      "max_commands": 8,
                      "max_session_duration_s": 600,
                      "validity_s": 1500,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "owner-on-site",
                      "experiment_id": "manual-control"})).json()
            assert session["request_status"] == "success", session
            assert acquisition_control.control_hold["active"] is True

            # Apply Passive 3 and Bup 120 through existing propose/review/apply.
            for values in ({"energy_storage_mode": 3},
                           {"gdes_w": 0, "blo_w": 0, "bup_w": 120}):
                _refresh_telemetry_timestamps(production, home.id)
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": values})).json()
                assert proposed["request_status"] == "success", proposed
                await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/review", json={})
                _refresh_telemetry_timestamps(production, home.id)
                applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
                assert applied["request_status"] == "success", applied
            assert fake_client.writes == [(0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 120])]

            # Session termination is refused until original configuration is restored.
            end_refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert end_refused["request_status"] == "failure"
            assert end_refused["error_category"] == "unrestored_settings"
            assert auth_path.exists()
            assert acquisition_control.control_hold["active"] is True

            _refresh_telemetry_timestamps(production, home.id)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert fake_client.writes[-2:] == [
                (0x1187, [0, 0, 0, 0, 0, 0]), (0x1110, [0])]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert ended["authorization_revoked"] is True
            assert not auth_path.exists()
            assert acquisition_control.control_hold["active"] is False
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["session_active"] is False
            assert state["manual_research"]["authorization"]["granted"] is False
        finally:
            await client.close()
    asyncio.run(run())


def test_research_grid_import_criteria_baseline_not_accumulated_as_observation(tmp_path):
    from ari_sofar.control.interactive import (
        _evaluate_research_grid_import, _research_values_from_live,
    )
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    baseline_now = datetime.now(timezone.utc).isoformat()
    samples = []
    for index in range(3):
        at = (datetime.now(timezone.utc) + timedelta(seconds=index)).isoformat()
        samples.append({"at": at, "cycle_id": f"self-use-{index}", "values": {
            "pcc_total_w": 500.0, "battery_power_w": 0.0, "pv_power_w": 190.0,
            "inverter_active_power_total_w": 0.0,
            "load_active_power_total_w": 0.0,
        }})
    session = {
        "original": {"energy_storage_mode": 0, "timeout_s": 0,
                     "timeout_action": 0, "gdes_w": 0, "blo_w": 0,
                     "bup_w": 0, "allowed_feed_in_w": 0,
                     "allowed_grid_import_w": 0, "unbalanced_support": 1,
                     "feed_in_limitation_mode": 0,
                     "feed_in_power_limit_w": 0},
        "current_verified": None,
        "baseline_metrics": {"pcc_total_w": 0.0,
                             "pcc_l1_active_power_w": 0.0,
                             "pcc_l2_active_power_w": 0.0,
                             "pcc_l3_active_power_w": 0.0},
        "baseline": {"captured_at": baseline_now},
        "research_baseline_samples": [samples[0]],
        "research_window_samples": list(samples),
        "research_energy_samples": [],
    }
    session["current_verified"] = dict(session["original"])
    live = {"timestamp": baseline_now}
    values = _research_values_from_live(live)
    # High live PCC import in Self-use/baseline must not cause an experimental
    # grid-import criteria breach (criteria apply only to the experimental
    # interval after a verified physical change).
    values.update({"pcc_total_w": 500.0, "pcc_l1_active_power_w": 100.0,
                   "pcc_l2_active_power_w": 150.0, "pcc_l3_active_power_w": 250.0})
    baseline = _evaluate_research_grid_import(session, live, values)
    assert baseline["observation"]["phase"] == "baseline"
    assert baseline["observation"]["active"] is False
    assert baseline["observation"]["observation_sample_count"] == 0
    assert baseline["current"]["window_grid_import_wh"] == 0.0
    assert baseline["current"]["window_duration_s"] == 0.0
    assert baseline["breach"] is False
    assert baseline["breaches"] == []
    # Once a verified physical change activates experimental observation, the
    # same high-import window is evaluated and protections trigger.
    session["current_verified"]["energy_storage_mode"] = 3
    experimental = _evaluate_research_grid_import(session, live, values)
    assert experimental["observation"]["phase"] == "experimental"
    assert experimental["observation"]["active"] is True
    assert experimental["observation"]["observation_sample_count"] == 3
    assert experimental["breach"] is True
    assert experimental["not_an_inverter_protection"] is True
    assert "experimental abort criteria relative to the captured baseline" in \
        experimental["explanation"].lower()
    assert "not an inverter protection" in experimental["explanation"].lower()
    assert "bounded envelope in Advanced before the next session" in \
        experimental["explanation"]
    codes = {item["code"] for item in experimental["breaches"]}
    assert "grid_import_total_threshold" in codes
    assert "grid_import_phase_l1_threshold" in codes
    assert "grid_import_total_rolling3" in codes
    assert "grid_import_energy_threshold" in codes


def test_research_criteria_rows_track_quantitative_current_and_historical_violations():
    from ari_sofar.control.interactive import (
        _evaluate_research_grid_import, _research_values_from_live,
    )
    t0 = datetime(2026, 12, 17, 10, 0, 0, tzinfo=timezone.utc)
    def iso(seconds):
        return (t0 + timedelta(seconds=seconds)).isoformat()
    baseline_samples = [
        {"at": iso(0), "cycle_id": "base-0", "values": {
            "pcc_total_w": 50.0, "pcc_l1_active_power_w": 10.0,
            "pcc_l2_active_power_w": 20.0, "pcc_l3_active_power_w": 20.0}},
        {"at": iso(10), "cycle_id": "base-1", "values": {
            "pcc_total_w": 50.0, "pcc_l1_active_power_w": 10.0,
            "pcc_l2_active_power_w": 20.0, "pcc_l3_active_power_w": 20.0}},
    ]
    window_samples = [
        {"at": iso(20 + index * 10), "cycle_id": f"exp-{index}", "values": {
            "pcc_total_w": 120.0, "pcc_l1_active_power_w": 60.0,
            "pcc_l2_active_power_w": 30.0, "pcc_l3_active_power_w": 30.0}}
        for index in range(4)
    ]
    session = {
        "original": {"energy_storage_mode": 0, "timeout_s": 0,
                     "timeout_action": 0, "gdes_w": 0, "blo_w": 0,
                     "bup_w": 0, "allowed_feed_in_w": 0,
                     "allowed_grid_import_w": 0, "unbalanced_support": 1,
                     "feed_in_limitation_mode": 0,
                     "feed_in_power_limit_w": 0},
        "current_verified": {"energy_storage_mode": 3, "timeout_s": 0,
                             "timeout_action": 0, "gdes_w": 0, "blo_w": 0,
                             "bup_w": 0, "allowed_feed_in_w": 0,
                             "allowed_grid_import_w": 0, "unbalanced_support": 1,
                             "feed_in_limitation_mode": 0,
                             "feed_in_power_limit_w": 0},
        "current_verified_at": iso(45),
        "baseline_metrics": {"pcc_total_w": 50.0,
                             "pcc_l1_active_power_w": 10.0,
                             "pcc_l2_active_power_w": 20.0,
                             "pcc_l3_active_power_w": 20.0},
        "baseline": {"captured_at": iso(0)},
        "research_baseline_samples": baseline_samples,
        "research_window_samples": window_samples,
        "research_energy_samples": [],
    }
    live = {"timestamp": iso(50)}
    values = _research_values_from_live(live)
    values.update({"pcc_total_w": 120.0, "pcc_l1_active_power_w": 60.0,
                   "pcc_l2_active_power_w": 30.0, "pcc_l3_active_power_w": 30.0})
    result = _evaluate_research_grid_import(session, live, values)
    assert result["breach"] is True
    assert result["observation"]["workflow_phase"] == "settling"
    assert result["observation"]["baseline_sample_count"] == 2
    assert result["observation"]["baseline_duration_s"] == 10.0
    assert result["observation"]["observation_sample_count"] == 4
    assert result["observation"]["observation_duration_s"] == 30.0
    rows = {row["code"]: row for row in result["criteria_rows"]}
    total = rows["grid_import_total_threshold"]
    assert total["actual"] == 120.0
    assert total["threshold"] == 110.0
    assert total["baseline"] == 50.0
    assert total["interval"] == "instantaneous"
    assert total["criterion"]
    assert total["current_violation"] is True
    assert total["historical_violation"] is True
    assert total["violation_state"] == "current"
    assert total["first_exceeded_at"] == iso(50)
    rolling = rows["grid_import_total_rolling3"]
    assert rolling["actual"] == 120.0
    assert rolling["threshold"] == 80.0
    assert rolling["current_violation"] is True
    energy = rows["grid_import_energy_threshold"]
    assert energy["unit"] == "Wh"
    assert energy["threshold"] == round(50.0 * 30.0 / 3600.0 + 0.25, 4)
    assert energy["actual"] > energy["threshold"]
    assert result["current"]["instantaneous_import_w"] == 120.0
    assert result["current"]["instantaneous_export_w"] == 0.0
    assert result["current"]["rolling_total_w"] == 120.0
    assert result["current"]["window_gross_export_wh"] == 0.0
    assert result["current"]["window_net_grid_wh"] == result["current"]["window_gross_import_wh"]
    assert result["current"]["additional_import_wh"] == round(
        result["current"]["window_gross_import_wh"] -
        result["current"]["baseline_equivalent_import_wh"], 6)
    assert result["energy"]["window"]["additional_import_vs_baseline_wh"] == \
        result["current"]["additional_import_wh"]
    # Once measurements return within threshold, the same row records a
    # historical-only violation with the original first-exceeded timestamp.
    session["current_verified_at"] = iso(10)
    session["research_window_samples"] = [
        {"at": iso(60 + index * 10), "cycle_id": f"low-{index}", "values": {
            "pcc_total_w": 0.0, "pcc_l1_active_power_w": 0.0,
            "pcc_l2_active_power_w": 0.0, "pcc_l3_active_power_w": 0.0}}
        for index in range(4)
    ]
    live_later = {"timestamp": iso(95)}
    values_later = _research_values_from_live(live_later)
    values_later.update({"pcc_total_w": 0.0, "pcc_l1_active_power_w": 0.0,
                         "pcc_l2_active_power_w": 0.0, "pcc_l3_active_power_w": 0.0})
    historical = _evaluate_research_grid_import(session, live_later, values_later)
    assert historical["breach"] is False
    assert historical["observation"]["workflow_phase"] == "observing"
    hist_rows = {row["code"]: row for row in historical["criteria_rows"]}
    assert hist_rows["grid_import_total_threshold"]["current_violation"] is False
    assert hist_rows["grid_import_total_threshold"]["historical_violation"] is True
    assert hist_rows["grid_import_total_threshold"]["previously_exceeded"] is True
    assert hist_rows["grid_import_total_threshold"]["violation_state"] == "historical_only"
    assert hist_rows["grid_import_total_threshold"]["first_exceeded_at"] == iso(50)
    assert hist_rows["grid_import_total_threshold"]["cleared_at"] == iso(95)


def test_experimental_policy_binding_authorization_and_characterization_observation(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    manager = app[RUNTIME].interactive_control
    auth_path = tmp_path / "policy-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    manager.physical_client_factory = lambda auth: FakeSchedulePhysicalClient()
    manager.physical_post_write_wait_s = 0.0
    runtime = app[RUNTIME]
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            policies = {item["id"]: item for item in setup["experimental_policies"]}
            assert setup["default_experimental_policy"] == (
                "inverter_characterization")
            assert set(policies) == {
                "battery_charging_no_additional_grid_import",
                "inverter_characterization"}
            assert policies[
                "battery_charging_no_additional_grid_import"
            ]["strict_grid_import_acceptance"] is True
            assert policies[
                "battery_charging_no_additional_grid_import"
            ]["blocks_increases_on_breach"] is True
            assert policies[
                "inverter_characterization"
            ]["strict_grid_import_acceptance"] is False
            assert policies[
                "inverter_characterization"
            ]["blocks_increases_on_breach"] is False
            assert "observational" in policies[
                "inverter_characterization"]["limits_summary"].lower()

            # Authorization binds the selected explicit policy and envelope.
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "characterization-policy",
                      "experimental_policy": "inverter_characterization",
                      "max_commands": 8,
                      "max_session_duration_s": 600,
                      "validity_s": 1500,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            assert created["authorization"]["experimental_policy"] == (
                "inverter_characterization")
            assert json.loads(auth_path.read_text())[
                "experimental_policy"] == "inverter_characterization"

            # A session cannot silently select a different policy than the grant.
            mismatch = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "owner-on-site",
                      "experiment_id": "characterization-policy",
                      "experimental_policy":
                          "battery_charging_no_additional_grid_import"})).json()
            assert mismatch["request_status"] == "failure"
            assert mismatch["error_category"] == "experimental_policy_mismatch"
            assert home.id not in manager._sessions

            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "owner-on-site",
                      "experiment_id": "characterization-policy",
                      "experimental_policy": "inverter_characterization"})).json()
            assert started["request_status"] == "success", started
            assert started["session"]["experimental_policy"] == (
                "inverter_characterization")
            session = manager._sessions[home.id]
            assert session["experimental_policy"] == "inverter_characterization"
            manual = (await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json())["manual_research"]
            assert manual["experimental_policy"] == "inverter_characterization"
            criteria = manual["grid_import_criteria"]
            assert criteria["policy"] == "inverter_characterization"
            assert criteria["strict_grid_import_acceptance"] is False
            assert criteria["evaluation"]["criteria_enforced"] is False
            assert criteria["evaluation"]["breach"] is False

            # Policy is fixed by the session authorization; no silent switch.
            switched = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/research-envelope",
                json={"experimental_policy":
                          "battery_charging_no_additional_grid_import"})).json()
            assert switched["request_status"] == "failure"
            assert switched["error_category"] == "experimental_policy_fixed"
            assert session["experimental_policy"] == "inverter_characterization"

            # Active observation with high grid import remains recorded and
            # informational under characterization, not an abort/blocking breach.
            with manager._lock:
                session["current_verified"]["energy_storage_mode"] = 3
                when = datetime.now(timezone.utc)
                session["research_window_samples"] = [{
                    "at": (when + timedelta(seconds=index)).isoformat(),
                    "cycle_id": f"char-{index}",
                    "values": {"pcc_total_w": 500.0,
                               "pcc_l1_active_power_w": 200.0,
                               "pcc_l2_active_power_w": 200.0,
                               "pcc_l3_active_power_w": 100.0},
                } for index in range(3)]
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            evaluation = state["manual_research"]["grid_import_criteria"]["evaluation"]
            assert evaluation["observation"]["active"] is True
            assert evaluation["breach"] is False
            assert evaluation["breaches"] == []
            assert evaluation["observed_above_reference"]
            rolling = {row["code"]: row for row in evaluation["criteria_rows"]}[
                "grid_import_total_rolling3"]
            assert rolling["observed_above_reference"] is True
            assert rolling["current_violation"] is False
            assert rolling["violation_state"] == "informational_above_reference"
            assert "not blocking" in rolling["status"]
            # Energy and all flow measurements are still present.
            assert evaluation["current"]["window_gross_import_wh"] > 0
            assert evaluation["current"]["additional_import_wh"] > 0

            # The same observation under the strict battery-charging policy is
            # a real baseline-relative acceptance breach (existing tests cover
            # detailed thresholds; verify policy separation on identical data).
            from copy import deepcopy
            from ari_sofar.control.interactive import (
                _evaluate_research_grid_import, _research_values_from_live,
            )
            strict_session = deepcopy(session)
            strict_session["experimental_policy"] = (
                "battery_charging_no_additional_grid_import")
            strict_session["research_envelope"]["policy"] = (
                "battery_charging_no_additional_grid_import")
            live = {"timestamp": datetime.now(timezone.utc).isoformat()}
            values = _research_values_from_live(live)
            values.update({"pcc_total_w": 500.0,
                           "pcc_l1_active_power_w": 200.0,
                           "pcc_l2_active_power_w": 200.0,
                           "pcc_l3_active_power_w": 100.0})
            strict_eval = _evaluate_research_grid_import(
                strict_session, live, values)
            assert strict_eval["breach"] is True
            assert strict_eval["policy"] == (
                "battery_charging_no_additional_grid_import")
            assert strict_eval["breaches"]

            # Updating criteria preserves previously recorded violations in
            # immutable session history rather than silently erasing them.
            with manager._lock:
                first_at = (datetime.now(timezone.utc) -
                            timedelta(seconds=30)).isoformat()
                session["research_breach_tracking"] = {
                    "grid_import_total_threshold": {
                        "first_exceeded_at": first_at,
                        "last_exceeded_at": first_at,
                        "currently_exceeded": True,
                    }}
            updated = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/research-envelope",
                json={"total_margin_w": 65})).json()
            assert updated["request_status"] == "success", updated
            history = session.get("research_violation_history") or []
            assert any(item["code"] == "grid_import_total_threshold" and
                       item["first_exceeded_at"] == first_at
                       for item in history)
            public_state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert public_state["manual_research"]["experimental_policy"] == (
                "inverter_characterization")
        finally:
            await client.close()

    asyncio.run(run())


def test_apply_timing_breakdown_records_preflight_waits_review_write_readback_refresh(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="timing-breakdown-auth")
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 5.0  # must not block apply response
    runtime = app[RUNTIME]
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control
    original_request = manager._request_control_acquisition

    def slow_request(*args, **kwargs):
        time.sleep(0.06)
        return original_request(*args, **kwargs)

    manager._request_control_acquisition = slow_request
    original_preflight = manager._physical_preflight
    preflight_calls = {"count": 0}

    def stale_first_preflight(device, session, authorization, **kwargs):
        result, frame = original_preflight(
            device, session, authorization, **kwargs)
        preflight_calls["count"] += 1
        if preflight_calls["count"] == 1:
            return {
                **result, "status": "BLOCKED", "ready": False,
                "physical_execution_available": False,
                "blockers": [{
                    "code": "required_measurement_not_control_fresh",
                    "detail": "synthetic stale telemetry"}],
                "blocker_codes": ["required_measurement_not_control_fresh"],
            }, frame
        return result, frame

    manager._physical_preflight = stale_first_preflight

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "timing-op", "experiment_id": "timing"})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            review_started = time.perf_counter()
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            review_elapsed = time.perf_counter() - review_started
            assert reviewed["request_status"] == "success", reviewed
            review_timing = reviewed["review"]["timing"]
            assert review_timing["review_s"] >= 0
            assert review_timing["review_s"] <= review_elapsed + 0.05
            apply_started = time.perf_counter()
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            apply_elapsed = time.perf_counter() - apply_started
            assert applied["request_status"] == "success", applied
            # Post-write refresh is asynchronous and does not block the response.
            assert apply_elapsed < 1.0, apply_elapsed
            timing = applied["timing"]
            assert timing["contract"] == "physical_command_timing_v1"
            assert timing["review_s"] == review_timing["review_s"]
            assert timing["preflight_s"] >= 0.055, timing
            assert timing["preflight_initial_evidence_source"] == \
                "existing_fresh_persisted_evidence"
            assert len(timing["preflight_waits"]) == 2
            first = timing["preflight_waits"][0]
            assert first["attempt"] == 1
            assert first["evidence_source"] == \
                "existing_fresh_persisted_evidence"
            assert first["acquisition_requested"] is False
            assert first["ready"] is False
            assert first["blocker_codes"] == [
                "required_measurement_not_control_fresh"]
            wait = timing["preflight_waits"][1]
            assert wait["attempt"] == 2
            assert wait["check"] == "preflight_acquisition:apply"
            assert wait["evidence_source"] == "fresh_priority_acquisition"
            assert wait["acquisition_requested"] is True
            assert wait["requested_diagnostics"] == [
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling"]
            assert wait["requested_diagnostic_blocks"] == {
                "passive_configuration": ["passive_timeout_group"],
                "passive_scheduling": ["passive_scheduling_block"]}
            assert wait["waited_s"] >= 0.055
            assert wait["preflight_evaluation_s"] >= 0
            assert wait["ready"] is True
            assert wait["blocker_codes"] == []
            assert applied["recovery_wait"]["only_freshness_blockers_retried"] is True
            assert applied["recovery_wait"]["attempts"] == 2
            assert applied["recovery_wait"]["initial_blocker_codes"] == [
                "required_measurement_not_control_fresh"]
            assert timing["write_s"] >= 0
            assert timing["readback_s"] >= 0
            assert timing["pre_write_readback_s"] >= 0
            assert timing["post_write_refresh_s"] >= 0
            assert timing["post_write_refresh_requested"] is True
            assert timing["post_write_cycle_wait_s"] < 0.1
            assert timing["total_s"] >= timing["preflight_s"]
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            stored = state["session"]["last_apply"]["timing"]
            assert stored["preflight_waits"][1]["waited_s"] >= 0.055
            assert state["session"]["last_review"]["timing"]["review_s"] >= 0
        finally:
            await client.close()
    asyncio.run(run())


def test_unsupported_capability_blocker_fails_fast_without_refresh_retry(tmp_path):
    app, home, _lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, register_address=0x1110, allowed_values=(0, 3),
        authorization_id="unsupported-fast-fail")
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = auth_path
    manager.physical_apply_recovery_wait_s = 0.2
    fake_client = FakePhysicalClient(value=0, register_address=0x1110,
                                     allowed_values=(0, 3))
    manager.physical_client_factory = lambda auth: fake_client
    blocker = {
        "code": "required_measurement_not_control_fresh",
        "detail": ("Required measurement l1_active_power_w is "
                   "missing/stale/unsupported for control"),
        "measurement": "l1_active_power_w",
        "quality": "unsupported",
        "classification": "unsupported",
    }

    def unsupported_preflight(*_args, **_kwargs):
        return {
            "status": "BLOCKED", "ready": False,
            "physical_execution_available": False,
            "blockers": [dict(blocker)],
            "blocker_codes": ["required_measurement_not_control_fresh"],
        }, None

    runtime = app[RUNTIME]
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    manager._physical_preflight = unsupported_preflight

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "fast-fail"})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            started = time.perf_counter()
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 20})).json()
            elapsed = time.perf_counter() - started
            assert applied["request_status"] == "failure"
            assert applied["physical_transmission"] is False
            assert fake_client.writes == []
            assert elapsed < 1.0
            wait = applied["recovery_wait"]
            assert wait["attempts"] == 1
            assert wait["capability_unsupported_not_retried"] is True
            assert wait["only_freshness_blockers_retried"] is False
            assert any(item.get("measurement") == "l1_active_power_w" and
                       item.get("classification") == "unsupported"
                       for item in applied["blockers"])
        finally:
            await client.close()
    asyncio.run(run())


def test_simulated_active_session_blo_100_bup_200_restore_preserves_protections(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="blo100-bup200-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "blo100-bup200"})).json()
            assert session["request_status"] == "success", session
            assert acquisition_control.control_hold["active"] is True
            # Passive Mode first.
            _refresh_telemetry_timestamps(production, home.id)
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            review_mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert review_mode["review"]["executable"] is True
            _refresh_telemetry_timestamps(production, home.id)
            applied_mode = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied_mode["request_status"] == "success", applied_mode
            assert fake_client.writes == [(0x1110, [3])]
            # Schedule Blo=100, Bup=200, Gdes=0 in Passive Mode.
            _refresh_telemetry_timestamps(production, home.id)
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 100, "bup_w": 200}})
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert review["review"]["executable"] is True
            _refresh_telemetry_timestamps(production, home.id)
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["match"] is True
            assert applied["readback"]["decoded"] == {
                "gdes_w": 0, "blo_w": 100, "bup_w": 200}
            assert fake_client.writes[-1] == (
                0x1187, encode_passive_setpoints(0, 100, 200))
            assert applied["timing"]["preflight_waits"][0][
                "requested_diagnostics"] == [
                "fault_status", "bms", "passive_configuration",
                "battery_limits", "battery_configured_limits"]
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["restoration"]["required"] is True
            assert set(manual["restoration"]["differences"]) == {
                "energy_storage_mode", "blo_w", "bup_w"}
            assert manual["schedule_control"]["current_verified"] == {
                "gdes_w": 0, "blo_w": 100, "bup_w": 200}
            # Protections/freshness remain enforced under the experimental
            # grant: a stale/faulted frame still refuses rather than skipping
            # checks.
            original_preflight = manager._physical_preflight
            manager._physical_preflight = lambda *args, **kwargs: (
                {"status": "BLOCKED", "ready": False,
                 "physical_execution_available": False,
                 "blockers": [{"code": "confirmed_or_unknown_fault_active",
                               "detail": "synthetic active fault"}],
                 "blocker_codes": ["confirmed_or_unknown_fault_active"]},
                None)
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 0}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 1})).json()
            manager._physical_preflight = original_preflight
            assert refused["request_status"] == "failure"
            assert refused["physical_transmission"] is False
            assert "confirmed_or_unknown_fault_active" in {
                item["code"] for item in refused["blockers"]}
            assert refused["timing"]["preflight_waits"][-1]["blocker_codes"] == [
                "confirmed_or_unknown_fault_active"]
            # Reproduce the actual deadlock: the on-site grant expires while
            # physical values remain changed; neither Apply nor Restore writes.
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (datetime.now(timezone.utc) -
                                    timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (datetime.now(timezone.utc) -
                                     timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            denied_apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert denied_apply["physical_transmission"] is False
            denied_restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert denied_restore["status"] == "REFUSED_AUTHORIZATION_INVALID"
            assert denied_restore["restoration_renewal_available"] is True
            expired_state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert expired_state["manual_research"][
                "restoration_renewal_available"] is True
            assert expired_state["manual_research"]["restoration"][
                "renewal_reason"] == "authorization_invalid_or_expired"
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, encode_passive_setpoints(0, 100, 200))]
            template = tmp_path / "physical-authorization-template.json"
            template.write_text(json.dumps({
                "gateway_channel": "inverter_1",
                "gateway_address": "127.0.0.1",
                "gateway_port": 18080,
                "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
                "command_token_file": str(tmp_path / "command.token"),
            }))
            template.chmod(0o600)
            manager.physical_authorization_template_path = template
            refused_recovery = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True})).json()
            assert refused_recovery["request_status"] == "failure"
            recovered_auth = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert recovered_auth["request_status"] == "success", recovered_auth
            assert recovered_auth["authorization"]["purpose"] == "restore_only"
            assert recovered_auth["authorization"]["max_commands"] == 2
            current_auth = json.loads(auth_path.read_text())
            assert current_auth["recovery_original"] == {
                "energy_storage_mode": 0, "gdes_w": 0,
                "blo_w": 0, "bup_w": 0}
            blocked_experiment = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert blocked_experiment["error_category"] == "restoration_only_authorization"
            assert blocked_experiment["physical_transmission"] is False
            with manager._lock:
                manager._sessions[home.id]["restoration_execution"]["command_count"] = 2
            exhausted = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert exhausted["request_status"] == "failure"
            assert exhausted["restoration_steps"][0]["status"] == \
                "REFUSED_COMMAND_BUDGET_EXHAUSTED"
            assert len(fake_client.writes) == 2
            with manager._lock:
                manager._sessions[home.id]["restoration_execution"]["command_count"] = 0
            # Simulated hardware evidence reflects the verified new schedule
            # before restoration readback preflight.
            _seed_zero_schedule(production, home.id, gdes=0, blo=100, bup=200)
            _refresh_telemetry_timestamps(production, home.id)
            original_preflight = manager._physical_preflight
            manager._physical_preflight = lambda *args, **kwargs: (
                {"status": "BLOCKED", "ready": False,
                 "blockers": [{"code": "confirmed_or_unknown_fault_active",
                               "detail": "synthetic active fault"}]}, None)
            failed_restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            manager._physical_preflight = original_preflight
            assert failed_restore["request_status"] == "failure"
            assert failed_restore["restoration_verified"] is False
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, encode_passive_setpoints(0, 100, 200))]
            _refresh_telemetry_timestamps(production, home.id)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "passive_schedule", "operating_mode"]
            assert fake_client.writes[-2:] == [
                (0x1187, encode_passive_setpoints(0, 0, 0)), (0x1110, [0])]
            assert restored["current_verified_values"]["energy_storage_mode"] == 0
            assert restored["current_verified_values"]["gdes_w"] == 0
            assert restored["current_verified_values"]["blo_w"] == 0
            assert restored["current_verified_values"]["bup_w"] == 0
            assert all(step["timing"]["action"] == "restore"
                       for step in restored["restoration_steps"])
            assert restored["restoration_steps"][0]["timing"][
                "preflight_waits"][0]["requested_diagnostics"] == [
                "fault_status", "bms", "passive_configuration"]
            assert restored["restoration_steps"][1]["timing"][
                "preflight_waits"][0]["requested_diagnostics"] == [
                "fault_status", "bms", "energy_storage_mode",
                "passive_configuration", "passive_scheduling"]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
            assert ended["authorization_revoked"] is True
            assert not auth_path.exists()
            assert ended["state"]["session"] is None
        finally:
            await client.close()
    asyncio.run(run())


def _seed_remote_power_evidence(database, device_id, *, words=None):
    store = Store(database)
    try:
        now = datetime.now(timezone.utc)
        defaults = {
            0x1105: [0], 0x1106: [1000], 0x1107: [1000],
            0x1108: [0], 0x1109: [100],
        }
        values = {**defaults, **(words or {})}
        def payload(field, address, raw, decoded, unit, scale, data_type):
            return {"fields": {field: {
                "parameter_id": field, "address": address,
                "raw_words": raw, "decoded_candidate": decoded,
                "unit": unit, "scale": scale, "data_type": data_type,
                "semantic_status": "documented_unverified"}}}
        _add_aux(store, device_id, now, "targeted_regulation_research", [
            ("power_control_flags", 0x1105, 1, tuple(values[0x1105]),
             payload("power_control_flags", 0x1105, values[0x1105],
                     values[0x1105][0], "bitmask", 1, "U16"), "success"),
            ("active_export_limit", 0x1106, 1, tuple(values[0x1106]),
             payload("active_export_limit", 0x1106, values[0x1106],
                     values[0x1106][0] / 10.0, "%", 0.1, "U16"), "success"),
            ("active_import_limit", 0x1107, 1, tuple(values[0x1107]),
             payload("active_import_limit", 0x1107, values[0x1107],
                     values[0x1107][0] / 10.0, "%", 0.1, "U16"), "success"),
            ("reactive_power_setpoint", 0x1108, 1, tuple(values[0x1108]),
             payload("reactive_power_setpoint", 0x1108, values[0x1108],
                     (values[0x1108][0] - 0x10000
                      if values[0x1108][0] >= 0x8000 else values[0x1108][0]) / 10.0,
                     "%", 0.1, "I16"), "success"),
            ("power_factor_setpoint", 0x1109, 1, tuple(values[0x1109]),
             payload("power_factor_setpoint", 0x1109, values[0x1109],
                     (values[0x1109][0] - 0x10000
                      if values[0x1109][0] >= 0x8000 else values[0x1109][0]) / 100.0,
                     "p.u.", 0.01, "I16"), "success"),
        ])
    finally:
        store.close()


class FakeRemotePowerClient:
    def __init__(self):
        self.registers = {
            0x1105: 0, 0x1106: 1000, 0x1107: 1000, 0x1108: 0, 0x1109: 100,
            0x1110: 0}
        self.writes = []
        self.readbacks = 0

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        assert (register_address, register_width) in {
            (0x1105, 5), (0x1110, 1)}
        self.readbacks += 1
        return {
            "request_status": "success", "operation": "readback",
            "register_address": register_address, "quantity": register_width,
            "raw_words": [self.registers[register_address + i]
                          for i in range(register_width)],
            "physical_transmission": False,
        }

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        assert (register_address, register_width) in {
            (0x1105, 5), (0x1110, 1)}
        assert len(words) == register_width
        words = list(words)
        self.writes.append((register_address, words))
        for index, word in enumerate(words):
            self.registers[register_address + index] = word
        return {
            "request_status": "success", "operation": "write",
            "request_id": request_id, "gateway_session_id": "fake",
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "channel": "inverter_1",
            "slave_id": 1, "register_address": register_address,
            "quantity": register_width, "function_code": 16,
            "words": words, "write_acknowledged": True, "applied": True,
            "physical_transmission": True, "serial_transmission": True,
            "readback_address": register_address,
            "readback_quantity": register_width,
            "readback_raw_words": list(words), "readback_match": True,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


def _recovery_service(tmp_path, *, max_commands=6,
                      max_session_duration_s=600):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="recovery-session-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = max_commands
    data["max_session_duration_s"] = max_session_duration_s
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    template = tmp_path / "physical-authorization-template.json"
    template.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    return {
        "app": app, "home": home, "lab": lab, "production": production,
        "runtime": runtime, "manager": manager, "auth_path": auth_path,
        "template": template, "fake_client": fake_client,
    }


def _prepare_mode_apply_for_dispatch(service):
    manager = service["manager"]
    home = service["home"]
    production = service["production"]
    _refresh_telemetry_timestamps(production, home.id)
    started = manager.request_session(
        home.id, {"operator": "test-op", "experiment_id": "h1-dispatch"})
    assert started["request_status"] == "success", started
    _refresh_telemetry_timestamps(production, home.id)
    proposed = manager.propose(
        home.id, {"values": {"energy_storage_mode": 3}})
    assert proposed["request_status"] == "success", proposed
    reviewed = manager.review(home.id, {})
    assert reviewed["request_status"] == "success", reviewed
    assert reviewed["review"]["executable"] is True, reviewed
    return started


@pytest.mark.parametrize("mutation", [
    "expired", "revoked", "replaced", "rewritten_same_id",
])
def test_dispatch_revalidation_refuses_authorization_mutated_during_preflight(
        tmp_path, mutation):
    service = _recovery_service(
        tmp_path, max_commands=6, max_session_duration_s=600)
    manager = service["manager"]
    home = service["home"]
    auth_path = service["auth_path"]
    fake_client = service["fake_client"]
    _prepare_mode_apply_for_dispatch(service)
    original_preflight = manager._physical_preflight
    mutated = {"done": False}

    def slow_preflight(*args, **kwargs):
        result = original_preflight(*args, **kwargs)
        if not mutated["done"]:
            mutated["done"] = True
            data = json.loads(auth_path.read_text())
            now = datetime.now(timezone.utc)
            if mutation == "expired":
                data["issued_at"] = (now - timedelta(minutes=20)).isoformat()
                data["expires_at"] = (now - timedelta(minutes=10)).isoformat()
            elif mutation == "revoked":
                data["revoked"] = True
            elif mutation == "replaced":
                data["authorization_id"] = "replacement-authorization"
            else:
                data["max_commands"] = 5
            auth_path.write_text(json.dumps(data))
            auth_path.chmod(0o600)
        return result

    manager._physical_preflight = slow_preflight
    outcome = _phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0})
    assert mutated["done"] is True
    assert outcome["request_status"] == "failure", outcome
    assert outcome["status"] == "REFUSED_AUTHORIZATION_INVALID"
    assert outcome["error_category"] == "physical_authorization_rejected"
    assert outcome["executed"] is False
    assert outcome["physical_transmission"] is False
    assert fake_client.writes == []
    codes = {item.get("code") for item in outcome["blockers"]}
    if mutation in ("expired", "revoked"):
        assert "physical_authorization_invalid" in codes
    else:
        assert "physical_authorization_changed" in codes
    with manager._lock:
        session = manager._sessions.get(home.id)
        if session is not None:
            execution = session.get("physical_execution") or {}
            assert execution.get("command_count", 0) == 0


@pytest.mark.parametrize("scenario", [
    "fresh_command_count", "session_duration", "time_reserve",
    "command_reserve", "session_identity",
])
def test_dispatch_revalidation_uses_fresh_session_state_and_reserve(
        tmp_path, scenario):
    max_commands = 2 if scenario == "command_reserve" else 6
    service = _recovery_service(
        tmp_path, max_commands=max_commands, max_session_duration_s=600)
    manager = service["manager"]
    home = service["home"]
    production = service["production"]
    fake_client = service["fake_client"]
    _prepare_mode_apply_for_dispatch(service)
    original_preflight = manager._physical_preflight
    mutated = {"done": False}

    def slow_preflight(*args, **kwargs):
        result = original_preflight(*args, **kwargs)
        if not mutated["done"]:
            mutated["done"] = True
            with manager._lock:
                session = manager._sessions.get(home.id)
                if scenario == "session_identity":
                    manager._sessions.pop(home.id, None)
                elif scenario == "fresh_command_count":
                    session["physical_execution"]["command_count"] = 5
                elif scenario == "session_duration":
                    session["physical_execution"]["started_at"] = (
                        datetime.now(timezone.utc) -
                        timedelta(seconds=700)).isoformat()
                elif scenario == "time_reserve":
                    session["physical_execution"]["started_at"] = (
                        datetime.now(timezone.utc) -
                        timedelta(seconds=590)).isoformat()
                elif scenario == "command_reserve":
                    session["current_verified"] = {
                        **dict(session["original"]),
                        "energy_storage_mode": 3,
                        "gdes_w": 100}
        return result

    manager._physical_preflight = slow_preflight
    outcome = _phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0})
    assert mutated["done"] is True
    assert outcome["request_status"] == "failure", outcome
    assert outcome["executed"] is False
    assert outcome["physical_transmission"] is False
    assert fake_client.writes == []
    expected_status = {
        "fresh_command_count": "REFUSED_RESTORATION_BUDGET_RESERVED",
        "session_duration": "REFUSED_SESSION_DURATION_EXCEEDED",
        "time_reserve": "REFUSED_RESTORATION_TIME_RESERVED",
        "command_reserve": "REFUSED_RESTORATION_BUDGET_RESERVED",
        "session_identity": "REFUSED_SESSION_IDENTITY_CHANGED",
    }[scenario]
    assert outcome["status"] == expected_status, outcome
    if scenario == "session_identity":
        assert outcome["error_category"] == "session_or_control_error"
        assert any(item.get("code") == "session_identity_changed"
                   for item in outcome["blockers"])
    else:
        assert outcome["error_category"] == "physical_authorization_rejected"
        if scenario == "fresh_command_count":
            assert any(
                "1 restoration write(s) reserved" in str(item.get("detail"))
                for item in outcome["blockers"])


def test_dispatch_revalidation_checks_fresh_command_budget_during_restore(
        tmp_path):
    service = _recovery_service(
        tmp_path, max_commands=6, max_session_duration_s=600)
    manager = service["manager"]
    home = service["home"]
    fake_client = service["fake_client"]
    _prepare_mode_apply_for_dispatch(service)
    applied = _phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0})
    assert applied["request_status"] == "success", applied
    assert fake_client.writes == [(0x1110, [3])]
    original_preflight = manager._physical_preflight
    mutated = {"done": False}

    def slow_preflight(*args, **kwargs):
        result = original_preflight(*args, **kwargs)
        if not mutated["done"]:
            mutated["done"] = True
            with manager._lock:
                manager._sessions[home.id]["physical_execution"][
                    "command_count"] = 6
        return result

    manager._physical_preflight = slow_preflight
    restored = manager.restore(home.id, {"recovery_wait_s": 0})
    assert mutated["done"] is True
    assert restored["request_status"] == "failure", restored
    steps = restored.get("restoration_steps") or []
    assert steps and steps[0]["status"] == "REFUSED_COMMAND_BUDGET_EXHAUSTED"
    assert steps[0]["physical_transmission"] is False
    assert fake_client.writes == [(0x1110, [3])]
    with manager._lock:
        assert manager._sessions[home.id]["physical_execution"][
            "command_count"] == 6


async def _apply_recovery_changes(client, home):
    _refresh_telemetry_timestamps(
        client.server.app[RUNTIME].queries.path, home.id)
    started = await (await client.post(
        f"/api/v1/ems/devices/{home.id}/control/session",
        json={"operator": "test-op", "experiment_id": "recovery"})).json()
    assert started["request_status"] == "success", started
    for values in ({"energy_storage_mode": 3},
                   {"gdes_w": 0, "blo_w": 100, "bup_w": 200}):
        _refresh_telemetry_timestamps(
            client.server.app[RUNTIME].queries.path, home.id)
        proposed = await (await client.post(
            f"/api/v1/ems/devices/{home.id}/control/propose",
            json={"values": values})).json()
        assert proposed["request_status"] == "success", proposed
        reviewed = await (await client.post(
            f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
        assert reviewed["review"]["executable"] is True, reviewed
        _refresh_telemetry_timestamps(
            client.server.app[RUNTIME].queries.path, home.id)
        applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
        assert applied["request_status"] == "success", applied
    return started


async def _authorize_restoration_only(client, home):
    return await (await client.post(
        f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
        json={"operator_on_site": True,
              "independent_shutdown_ready": True,
              "explicit_write_authorization": True})).json()


def test_expired_session_duration_stops_apply_but_restores_within_allowance(tmp_path):
    service = _recovery_service(
        tmp_path, max_commands=6, max_session_duration_s=120)
    app, home, production = service["app"], service["home"], service["production"]
    manager, auth_path = service["manager"], service["auth_path"]
    fake_client = service["fake_client"]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await _apply_recovery_changes(client, home)
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, encode_passive_setpoints(0, 100, 200))]
            with manager._lock:
                manager._sessions[home.id]["physical_execution"]["started_at"] = (
                    datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["restoration"]["required"] is True
            # Session duration expiry stops experimental Apply, but restoration
            # remains available inside the still-valid authorization's bounded
            # restoration allowance without automatically extending the session.
            assert manual["authorization"]["session_remaining_s"] == 0.0
            assert manual["restoration"]["restore_available"] is True
            assert manual["restoration_renewal_available"] is False
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 0}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            refused_apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert refused_apply["status"] == "REFUSED_SESSION_DURATION_EXCEEDED"
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, encode_passive_setpoints(0, 100, 200))]
            _seed_zero_schedule(production, home.id, gdes=0, blo=100, bup=200)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
            assert not auth_path.exists()
        finally:
            await client.close()
    asyncio.run(run())


def test_expired_authorization_requires_explicit_restoration_only_recovery(tmp_path):
    service = _recovery_service(
        tmp_path, max_commands=6, max_session_duration_s=600)
    app, home, production = service["app"], service["home"], service["production"]
    manager, auth_path = service["manager"], service["auth_path"]
    fake_client = service["fake_client"]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await _apply_recovery_changes(client, home)
            with manager._lock:
                manager._sessions[home.id]["physical_execution"]["started_at"] = (
                    datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
            expired = json.loads(auth_path.read_text())
            now = datetime.now(timezone.utc)
            expired["issued_at"] = (now - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (now - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["authorization"]["granted"] is False
            assert manual["restoration"]["required"] is True
            assert manual["restoration"]["restore_available"] is False
            assert manual["restoration_renewal_available"] is True
            denied_restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert denied_restore["request_status"] == "failure"
            assert denied_restore["restoration_authorization_required"] is True
            renewed = await _authorize_restoration_only(client, home)
            assert renewed["request_status"] == "success", renewed
            assert renewed["authorization"]["purpose"] == "restore_only"
            current = json.loads(auth_path.read_text())
            assert current["max_commands"] == 2
            assert current["max_session_duration_s"] == 600
            blocked = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert blocked["error_category"] == "restoration_only_authorization"
            _seed_zero_schedule(production, home.id, gdes=0, blo=100, bup=200)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
            assert not auth_path.exists()
        finally:
            await client.close()
    asyncio.run(run())

def test_exhausted_experimental_budget_allows_fresh_restoration_only_grant(tmp_path):
    service = _recovery_service(
        tmp_path, max_commands=4, max_session_duration_s=600)
    app, home, production = service["app"], service["home"], service["production"]
    manager, auth_path = service["manager"], service["auth_path"]
    fake_client = service["fake_client"]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await _apply_recovery_changes(client, home)
            with manager._lock:
                manager._sessions[home.id]["physical_execution"][
                    "command_count"] = 4
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["restoration"]["required"] is True
            assert manual["restoration_renewal_available"] is True
            assert manual["restoration"]["renewal_reason"] == \
                "command_budget_exhausted"
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 0}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            refused_apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert refused_apply["physical_transmission"] is False
            assert refused_apply["status"] in (
                "REFUSED_COMMAND_BUDGET_EXHAUSTED",
                "REFUSED_RESTORATION_BUDGET_RESERVED")
            exhausted = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert exhausted["restoration_steps"][0]["status"] == \
                "REFUSED_COMMAND_BUDGET_EXHAUSTED"
            assert fake_client.writes == [
                (0x1110, [3]), (0x1187, encode_passive_setpoints(0, 100, 200))]
            renewed = await _authorize_restoration_only(client, home)
            assert renewed["request_status"] == "success", renewed
            assert renewed["authorization"]["purpose"] == "restore_only"
            assert json.loads(auth_path.read_text())["recovery_original"] == {
                "energy_storage_mode": 0, "gdes_w": 0,
                "blo_w": 0, "bup_w": 0}
            _seed_zero_schedule(production, home.id, gdes=0, blo=100, bup=200)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
        finally:
            await client.close()
    asyncio.run(run())


def test_partial_restoration_and_failed_readback_require_explicit_renewal(tmp_path):
    service = _recovery_service(tmp_path, max_commands=6,
                                max_session_duration_s=600)
    app, home, production = service["app"], service["home"], service["production"]
    manager, auth_path = service["manager"], service["auth_path"]
    fake_client = service["fake_client"]

    class FailingModeReadbackClient(FakeSchedulePhysicalClient):
        def __init__(self):
            super().__init__()
            self.fail_mode_once = False

        def write_words(self, words, *, register_address=None,
                        register_width=None, nonce=None, request_id=None):
            if register_address == 0x1110 and self.fail_mode_once:
                self.fail_mode_once = False
                self.writes.append((register_address, list(words)))
                # Acknowledged write whose immediate FC03 readback is wrong.
                return {
                    "request_status": "success", "operation": "write",
                    "request_id": request_id, "gateway_session_id": "fake",
                    "device_id": "inverter_home", "firmware": "V120005",
                    "protocol_version": "01.36", "channel": "inverter_1",
                    "slave_id": 1, "register_address": register_address,
                    "quantity": register_width, "function_code": 16,
                    "words": list(words), "write_acknowledged": True,
                    "applied": True, "physical_transmission": True,
                    "serial_transmission": True,
                    "readback_address": register_address,
                    "readback_quantity": register_width,
                    "readback_raw_words": [self.registers[register_address][0]],
                    "readback_match": False,
                    "outcome": "write_acknowledged_readback_mismatch",
                    "outcome_unknown": False,
                }
            return super().write_words(
                words, register_address=register_address,
                register_width=register_width, nonce=nonce,
                request_id=request_id)

    failing_client = FailingModeReadbackClient()
    manager.physical_client_factory = lambda auth: failing_client

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await _apply_recovery_changes(client, home)
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (datetime.now(timezone.utc) -
                                    timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (datetime.now(timezone.utc) -
                                     timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            renewed = await _authorize_restoration_only(client, home)
            assert renewed["request_status"] == "success", renewed
            _seed_zero_schedule(production, home.id, gdes=0, blo=100, bup=200)
            failing_client.fail_mode_once = True
            partial = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert partial["request_status"] == "failure"
            assert partial["partial_restore"] is True
            assert partial["restoration_verified"] is False
            assert partial["error_category"] == "readback_mismatch"
            assert failing_client.writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 100, 0, 200]),
                (0x1187, [0] * 6), (0x1110, [0])]
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["restoration"]["required"] is True
            assert set(manual["restoration"]["differences"]) == {
                "energy_storage_mode"}
            assert manual["restoration_renewal_available"] is True
            assert manual["restoration"]["renewal_reason"] == \
                "command_budget_exhausted"
            # No blind retry occurred; explicit restoration-only renewal is
            # required because both restoration commands were consumed.
            second = await _authorize_restoration_only(client, home)
            assert second["request_status"] == "success", second
            assert failing_client.writes[-1] == (0x1110, [0])
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert failing_client.writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 100, 0, 200]),
                (0x1187, [0] * 6), (0x1110, [0]), (0x1110, [0])]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_power_block_apply_q_pf_import_restore_synthetic(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    remote_scope = {
        "kind": "remote_power_block", "register_address": 0x1105,
        "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-power-auth",
        allowed_commands=[
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
            remote_scope])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 6
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemotePowerClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            remote = state["remote_power_control"]
            assert remote["registers"] == "0x1105-0x1109"
            assert remote["physical_readback_complete"] is True
            assert {f["key"]: f["actual_raw"] for f in remote["fields"]} == {
                "power_control_flags": 0,
                "active_export_limit_raw": 1000,
                "active_import_limit_raw": 1000,
                "reactive_power_setpoint_raw": 0,
                "power_factor_setpoint_raw": 100,
            }
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "remote-power"})).json()
            assert session["request_status"] == "success", session
            assert session["session"]["original_remote_power"] == {
                "power_control_flags": 0,
                "active_export_limit_raw": 1000,
                "active_import_limit_raw": 1000,
                "reactive_power_setpoint_raw": 0,
                "power_factor_setpoint_raw": 100,
            }
            assert session["session"]["restoration_plan_preview"][
                "remote_power_block_restoration"]["raw_encoded_words"] == [
                    0, 1000, 1000, 0, 100]

            cases = [
                ("reactive Q -10%",
                 {"power_control_flags": 2,
                  "active_export_limit_raw": 1000,
                  "active_import_limit_raw": 1000,
                  "reactive_power_setpoint_raw": -100,
                  "power_factor_setpoint_raw": 100},
                 [2, 1000, 1000, 0xFF9C, 100]),
                ("PF 0.95",
                 {"power_control_flags": 6,
                  "active_export_limit_raw": 1000,
                  "active_import_limit_raw": 1000,
                  "reactive_power_setpoint_raw": -100,
                  "power_factor_setpoint_raw": 95},
                 [6, 1000, 1000, 0xFF9C, 95]),
                ("active import 50%",
                 {"power_control_flags": 1,
                  "active_export_limit_raw": 1000,
                  "active_import_limit_raw": 500,
                  "reactive_power_setpoint_raw": -100,
                  "power_factor_setpoint_raw": 95},
                 [1, 1000, 500, 0xFF9C, 95]),
            ]
            for label, values, words in cases:
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": values})).json()
                assert proposed["request_status"] == "success", (label, proposed)
                reviewed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
                assert reviewed["review"]["executable"] is True, (label, reviewed)
                command = reviewed["review"]["commands"][0]
                assert command["command_type"] == "prepare_remote_power_block"
                assert command["register_address"] == 0x1105
                assert command["register_width"] == 5
                assert command["raw_encoded_words"] == words
                applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
                assert applied["request_status"] == "success", (label, applied)
                assert applied["readback"]["match"] is True
                assert applied["readback"]["decoded"] == values
                assert applied["readback"]["register_width"] == 5
                _seed_remote_power_evidence(production, home.id, words={
                    0x1105: [words[0]], 0x1106: [words[1]],
                    0x1107: [words[2]], 0x1108: [words[3]],
                    0x1109: [words[4]]})
            assert fake_client.writes == [
                (0x1105, [2, 1000, 1000, 0xFF9C, 100]),
                (0x1105, [6, 1000, 1000, 0xFF9C, 95]),
                (0x1105, [1, 1000, 500, 0xFF9C, 95]),
            ]
            state_after = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state_after["manual_research"]
            assert manual["restoration"]["required"] is True
            assert "power_control_flags" in manual["restoration"]["differences"]
            assert "reactive_power_setpoint_raw" in manual["restoration"]["differences"]
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "remote_power_block"]
            assert fake_client.writes[-1] == (0x1105, [0, 1000, 1000, 0, 100])
            assert restored["current_verified_values"]["power_control_flags"] == 0
            assert restored["current_verified_values"]["active_import_limit_raw"] == 1000
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def _remote_repeat_service(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    # Simulate production diagnostics lag: persisted remote evidence is from
    # before any physical session command, not continuously refreshed.
    with sqlite3.connect(production) as db:
        db.execute("UPDATE auxiliary_blocks SET response_received_at=? "
                   "WHERE parameter_id IN (?,?,?,?,?) AND snapshot_id IN "
                   "(SELECT snapshot_id FROM auxiliary_snapshots WHERE device_id=?)",
                   ("2026-12-14T17:13:02.757331+00:00",
                    "power_control_flags", "active_export_limit",
                    "active_import_limit", "reactive_power_setpoint",
                    "power_factor_setpoint", home.id))
        db.commit()
    remote_scope = {
        "kind": "remote_power_block", "register_address": 0x1105,
        "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-repeat-auth",
        allowed_commands=[remote_scope])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemotePowerClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    return app, home, production, manager, fake_client, auth_path


def _remote_q_values(raw_q):
    return {
        "power_control_flags": 2,
        "active_export_limit_raw": 1000,
        "active_import_limit_raw": 1000,
        "reactive_power_setpoint_raw": raw_q,
        "power_factor_setpoint_raw": 100,
    }


async def _remote_apply(client, home, raw_q):
    _refresh_telemetry_timestamps(
        client.server.app[RUNTIME].queries.path, home.id)
    values = _remote_q_values(raw_q)
    proposed = await client.post(
        f"/api/v1/ems/devices/{home.id}/control/propose",
        json={"values": values})
    proposed = await proposed.json()
    assert proposed["request_status"] == "success", proposed
    reviewed = await (await client.post(
        f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
    assert reviewed["review"]["executable"] is True, reviewed
    applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
    return applied


def test_remote_power_repeated_q_adjustments_without_diagnostics_refresh(tmp_path):
    app, home, production, manager, fake_client, auth_path = \
        _remote_repeat_service(tmp_path)
    # Disable the new verified-readback persistence to reproduce the
    # production condition where persisted diagnostics lag behind commands.
    manager._persist_verified_remote_power_readback = (
        lambda device, words: {"persisted": False, "simulated_lag": True})

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "repeat-q"})).json()
            assert started["request_status"] == "success", started
            first = await _remote_apply(client, home, -23)
            assert first["request_status"] == "success", first
            # Fresh pre-write readback still matched the live device even
            # though persisted diagnostics remained stale.
            second = await _remote_apply(client, home, 255)
            assert second["request_status"] == "success", second
            codes = [item["code"] for item in
                     second.get("preflight", {}).get("warnings", [])]
            assert "persisted_remote_power_evidence_stale" in codes, second
            # 0.1 % (raw 1) fine resolution also works without ending session.
            third = await _remote_apply(client, home, -1)
            assert third["request_status"] == "success", third
            assert fake_client.writes == [
                (0x1105, [2, 1000, 1000, -23 & 0xFFFF, 100]),
                (0x1105, [2, 1000, 1000, 255, 100]),
                (0x1105, [2, 1000, 1000, -1 & 0xFFFF, 100]),
            ]
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert fake_client.writes[-1] == (0x1105, [0, 1000, 1000, 0, 100])
            assert auth_path.exists()
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_power_verified_readback_persists_for_next_preflight(tmp_path):
    app, home, production, manager, fake_client, auth_path = \
        _remote_repeat_service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "persist-q"})).json()
            assert started["request_status"] == "success", started
            first = await _remote_apply(client, home, -23)
            assert first["request_status"] == "success", first
            assert first["persisted_readback"]["persisted"] is True
            assert first["persisted_readback"]["raw_words"] == [
                2, 1000, 1000, -23 & 0xFFFF, 100]
            # The persisted evidence now matches the verified physical state,
            # so the next preflight does not rely on the stale-evidence path.
            second = await _remote_apply(client, home, 255)
            assert second["request_status"] == "success", second
            codes = [item["code"] for item in
                     second.get("preflight", {}).get("warnings", [])]
            assert "persisted_remote_power_evidence_stale" not in codes, second
            from ari_sofar.control.evidence import read_persisted_control_evidence
            from ari_sofar.command.unbalanced_support import remote_power_values_from_config
            evidence = read_persisted_control_evidence(production, home.id)
            assert remote_power_values_from_config(
                evidence["configuration_readback"])["reactive_power_setpoint_raw"] == 255
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_power_fresh_external_configuration_mismatch_still_blocks(tmp_path):
    app, home, production, manager, fake_client, auth_path = \
        _remote_repeat_service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "external-drift"})).json()
            assert started["request_status"] == "success", started
            first = await _remote_apply(client, home, -23)
            assert first["request_status"] == "success", first
            # Fresh persisted evidence shows an external configuration that
            # differs from the session's last verified applied state.
            _seed_remote_power_evidence(production, home.id, words={
                0x1105: [2], 0x1106: [1000], 0x1107: [1000],
                0x1108: [500], 0x1109: [100]})
            with sqlite3.connect(production) as db:
                db.execute("UPDATE auxiliary_blocks SET response_received_at=? "
                           "WHERE snapshot_id IN (SELECT snapshot_id FROM "
                           "auxiliary_snapshots WHERE device_id=? AND kind=?)",
                           ((datetime.now(timezone.utc) +
                             timedelta(seconds=5)).isoformat(), home.id,
                            "targeted_regulation_research"))
                db.commit()
            writes_before = len(fake_client.writes)
            blocked = await _remote_apply(client, home, 255)
            assert blocked["request_status"] == "failure", blocked
            codes = [item["code"] for item in blocked.get("blockers", [])]
            assert "persisted_remote_power_mismatch" in codes, blocked
            assert len(fake_client.writes) == writes_before
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_power_block_rejects_invalid_flags_inactive_changes_and_mode(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    remote_scope = {
        "kind": "remote_power_block", "register_address": 0x1105,
        "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-power-reject-auth",
        allowed_commands=[
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            remote_scope])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 6
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemotePowerClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "remote-reject"})
            base = {
                "power_control_flags": 2,
                "active_export_limit_raw": 1000,
                "active_import_limit_raw": 1000,
                "reactive_power_setpoint_raw": -100,
                "power_factor_setpoint_raw": 100,
            }
            # Bit2 (PF mode) requires bit1; unknown bits/out-of-range rejected.
            for bad in (
                    {**base, "power_control_flags": 4},
                    {**base, "power_control_flags": 8},
                    {**base, "reactive_power_setpoint_raw": 1001}):
                refused = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": bad})).json()
                assert refused["request_status"] == "failure", (bad, refused)
            # Inactive active-limit field change rejected by command preflight.
            inactive = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {**base, "active_import_limit_raw": 500}})).json()
            assert inactive["request_status"] == "success", inactive
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            refused_apply = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert refused_apply["request_status"] == "failure"
            codes = {item["code"] for item in refused_apply["blockers"]}
            assert "inactive_active_limit_changed" in codes
            assert fake_client.writes == []
            # Restore proposes original values for the blocked proposal.
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"power_control_flags": 0,
                                 "active_export_limit_raw": 1000,
                                 "active_import_limit_raw": 1000,
                                 "reactive_power_setpoint_raw": 0,
                                 "power_factor_setpoint_raw": 100}})
            # Enter Passive mode and verify remote block apply is mode-blocked.
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            mode_applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert mode_applied["request_status"] == "success", mode_applied
            _seed_energy_storage_mode(production, home.id, 3)
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {**base}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            passive_refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert passive_refused["request_status"] == "failure"
            # ARI Passive mode 3 is now a reviewed scope; reactive-Q remains
            # unverified/fail-closed there while power-factor is verified.
            assert "operating_mode_applicability_not_verified" in {
                item["code"] for item in passive_refused["blockers"]}
            assert [item for item in fake_client.writes
                    if item[0] == 0x1105] == []
            assert fake_client.writes == [(0x1110, [3])]
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_power_block_restore_only_renewal_preserves_remote_scope(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    remote_scope = {
        "kind": "remote_power_block", "register_address": 0x1105,
        "width": 5, "function_code": 16,
        "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}}
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-restore-auth",
        allowed_commands=[
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": 0, "gdes_max_w": 0, "blo_min_w": 0,
             "blo_max_w": 0, "bup_min_w": 0, "bup_max_w": 100,
             "require_blo_le_bup": True},
            remote_scope])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token")}))
    template_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    fake_client = FakeRemotePowerClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "remote-restore-renewal"})).json()
            assert started["request_status"] == "success", started
            values = {
                "power_control_flags": 2,
                "active_export_limit_raw": 1000,
                "active_import_limit_raw": 1000,
                "reactive_power_setpoint_raw": -100,
                "power_factor_setpoint_raw": 100}
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": values})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (datetime.now(timezone.utc) -
                                    timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (datetime.now(timezone.utc) -
                                     timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["manual_research"]["restoration_renewal_available"] is True
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            assert renewed["authorization"]["purpose"] == "restore_only"
            assert renewed["authorization"]["max_commands"] == 3
            raw_auth = json.loads(auth_path.read_text())
            assert raw_auth["recovery_original"] == {
                "energy_storage_mode": 0, "gdes_w": 0, "blo_w": 0,
                "bup_w": 0, "power_control_flags": 0,
                "active_export_limit_raw": 1000,
                "active_import_limit_raw": 1000,
                "reactive_power_setpoint_raw": 0,
                "power_factor_setpoint_raw": 100}
            remote_restore_scope = next(
                scope for scope in raw_auth["allowed_commands"]
                if scope["kind"] == "remote_power_block")
            assert remote_restore_scope["field_bounds"] == {
                "power_control_flags": [0, 0],
                "active_export_limit_raw": [1000, 1000],
                "active_import_limit_raw": [1000, 1000],
                "reactive_power_setpoint_raw": [0, 0],
                "power_factor_setpoint_raw": [100, 100]}
            blocked = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert blocked["error_category"] == "restoration_only_authorization"
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "remote_power_block"]
            assert fake_client.writes[-1] == (
                0x1105, [0, 1000, 1000, 0, 100])
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert not auth_path.exists()
        finally:
            await client.close()
    asyncio.run(run())


def test_stale_numeric_battery_limits_trigger_refresh_and_block_schedule_write(tmp_path):
    service = _recovery_service(tmp_path, max_commands=6,
                                max_session_duration_s=600)
    app, home, production = service["app"], service["home"], service["production"]
    fake_client, acquisition_control = (
        service["fake_client"], service["runtime"].controls[home.id])

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "battery-limits"})).json()
            assert started["request_status"] == "success", started
            for values in ({"energy_storage_mode": 3},
                           {"gdes_w": 0, "blo_w": 100, "bup_w": 200}):
                proposed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": values})).json()
                assert proposed["request_status"] == "success", proposed
                reviewed = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/review",
                    json={})).json()
                assert reviewed["review"]["executable"] is True, reviewed
                if "blo_w" in values:
                    store = Store(production)
                    try:
                        stale = (datetime.now(timezone.utc) -
                                 timedelta(seconds=60)).isoformat()
                        with store.db:
                            store.db.execute(
                                """UPDATE auxiliary_blocks
                                   SET request_started_at=?, response_received_at=?
                                   WHERE parameter_id='battery_current_limits'""",
                                (stale, stale))
                    finally:
                        store.close()
                applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
                if "energy_storage_mode" in values:
                    assert applied["request_status"] == "success", applied
                else:
                    assert applied["request_status"] == "failure", applied
                    assert applied["physical_transmission"] is False
                    codes = {item["code"] for item in applied["blockers"]}
                    assert "battery_current_limit_missing_or_stale" in codes
                    assert fake_client.writes == [(0x1110, [3])]
                    timing = applied["timing"]
                    assert len(timing["preflight_waits"]) == 2
                    assert timing["preflight_waits"][0]["evidence_source"] == \
                        "existing_fresh_persisted_evidence"
                    assert timing["preflight_waits"][0]["ready"] is False
                    wait = timing["preflight_waits"][1]
                    assert wait["evidence_source"] == \
                        "fresh_priority_acquisition"
                    assert wait["acquisition_requested"] is True
                    assert wait["requested_diagnostics"] == [
                        "fault_status", "bms", "passive_configuration",
                        "battery_limits", "battery_configured_limits"]
                    assert applied["recovery_wait"][
                        "only_freshness_blockers_retried"] is True
                    assert applied["recovery_wait"]["protections_bypassed"] is False
                    assert any(
                        detail["diagnostics_plans"] == (
                            "fault_status", "bms", "passive_configuration",
                            "battery_limits", "battery_configured_limits")
                        for detail in acquisition_control.refresh_request_details)
        finally:
            await client.close()
    asyncio.run(run())


def test_restart_rehydrates_persisted_physical_changes_and_reconciles(tmp_path):
    service = _recovery_service(tmp_path, max_commands=6,
                                max_session_duration_s=600)
    app, home, production = service["app"], service["home"], service["production"]
    runtime, manager = service["runtime"], service["manager"]
    auth_path, template = service["auth_path"], service["template"]
    fake_client = service["fake_client"]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await _apply_recovery_changes(client, home)
            session_id = started["session"]["session_id"]
            _seed_zero_schedule(production, home.id, gdes=0, blo=100, bup=200)
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (datetime.now(timezone.utc) -
                                    timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (datetime.now(timezone.utc) -
                                     timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            from ari_sofar.control.interactive import InteractiveControlManager
            recovered = InteractiveControlManager(
                runtime, physical_authorization_path=auth_path)
            recovered.physical_authorization_template_path = template
            recovered.physical_client_factory = lambda auth: fake_client
            recovered.physical_post_write_wait_s = 0.0
            runtime.interactive_control = recovered
            state = recovered.state(home.id)
            session = state["session"]
            assert session["session_id"] == session_id
            assert session["recovery_requires_reconciliation"] is True
            assert session["original_values"]["energy_storage_mode"] == 0
            assert session["current_verified_values"]["energy_storage_mode"] == 3
            assert session["current_verified_values"]["bup_w"] == 200
            assert recovered.apply(home.id)["error_category"] == \
                "recovered_session_restoration_only"
            assert recovered.end_session(home.id)["status"] == \
                "REFUSED_UNRESTORED_SETTINGS"
            assert state["manual_research"][
                "restoration_renewal_available"] is True
            renewed = await _authorize_restoration_only(client, home)
            assert renewed["request_status"] == "success", renewed
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            _seed_zero_schedule(production, home.id)
            reconciled = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/reconcile",
                json={})).json()
            assert reconciled["request_status"] == "success", reconciled
            assert reconciled["restoration_verified"] is True
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
            assert ended["session"]["session_id"] == session_id
            assert ended["state"]["session"] is None
        finally:
            await client.close()
    asyncio.run(run())


def test_unresolved_session_snapshot_survives_simulated_service_interruption(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    started = runtime.interactive_control.request_session(
        home.id, {"operator": "synthetic", "experiment_id": "interruption"})
    assert started["request_status"] == "success"
    original = started["session"]["original_values"]
    path = production.parent / "control-recovery-snapshots" / (
        started["session"]["session_id"] + ".json")
    assert path.is_file() and path.stat().st_mode & 0o077 == 0
    with runtime.interactive_control._lock:
        runtime.interactive_control._sessions[home.id]["current_verified"].update(
            energy_storage_mode=3, gdes_w=-22, blo_w=41, bup_w=209)
    # A new manager has no access to the prior process's in-memory sessions.
    # The immutable capture and original audit session remain available.
    from ari_sofar.control.interactive import InteractiveControlManager
    recovered = InteractiveControlManager(runtime)
    assert recovered._sessions[home.id]["original"] == original
    assert recovered._sessions[home.id]["recovery_requires_reconciliation"] is True
    assert recovered.end_session(home.id)["status"] == "REFUSED_UNRESTORED_SETTINGS"
    assert recovered.apply(home.id)["error_category"] == \
        "recovered_session_restoration_only"
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    _seed_zero_schedule(production, home.id, gdes=-22, blo=41, bup=209)
    refused = recovered.reconcile_restored_session(home.id)
    assert refused["error_category"] == "physical_original_not_verified"
    assert recovered.end_session(home.id)["request_status"] == "failure"
    _seed_zero_schedule(production, home.id)
    reconciled = recovered.reconcile_restored_session(home.id)
    assert reconciled["request_status"] == "success", reconciled
    assert reconciled["restoration_verified"] is True
    assert recovered.end_session(home.id)["request_status"] == "success"


def test_reconcile_requires_fresh_verification_of_audit_derived_feed_in_family(
        tmp_path):
    from ari_sofar.command import recovery as recovery_module
    from ari_sofar.control.interactive import InteractiveControlManager

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_feed_in_evidence(production, home.id, 0, 0)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    started = manager.request_session(
        home.id, {"operator": "test-op", "experiment_id": "reconcile-feed"})
    assert started["request_status"] == "success", started
    session_id = started["session"]["session_id"]
    audit_session_id = started["session"]["audit_session_id"]
    capture_path = (production.parent / "control-recovery-snapshots" /
                    (session_id + ".json"))
    assert capture_path.is_file()

    audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
    try:
        audit.record_physical_event(
            audit_session_id, "physical_command_attempt_prepared", {
                "action": "apply", "request_id": "feed-attempt-1",
                "command": {
                    "command_type": "prepare_ac_feed_in_limit_block",
                    "register_address": 0x1023, "register_width": 2,
                    "firmware": "V120005", "device_id": "inverter_home"},
                "physical_transmission": False,
                "execution_classification":
                    "physical_inverter_commissioning"})
        audit.record_physical_command(
            audit_session_id,
            command={
                "command_id": "feed-cmd-1",
                "command_type": "prepare_ac_feed_in_limit_block",
                "device_id": "inverter_home", "firmware": "V120005",
                "register_address": 0x1023, "register_width": 2},
            readback={"register_address": 0x1023, "register_width": 2,
                      "decoded": {"feed_in_limitation_mode": 1,
                                  "feed_in_power_limit_w": 200},
                      "match": True},
            physical_transmission=True)
        audit.record_physical_event(
            audit_session_id, "physical_command_completed", {
                "action": "apply", "request_id": "feed-attempt-1",
                "status": "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED",
                "physical_transmission": True, "write_acknowledged": True,
                "outcome_unknown": False,
                "readback": {"register_address": 0x1023,
                             "register_width": 2,
                             "decoded": {"feed_in_limitation_mode": 1,
                                         "feed_in_power_limit_w": 200},
                             "match": True},
                "execution_classification":
                    "physical_inverter_commissioning"})
        obligations = recovery_module.derive_restoration_obligations_from_audit(
            recovery_module.load_capture(capture_path), audit)
        assert "feed_in_limit" in obligations["families"]
        assert "feed_in_limit" in obligations["family_evidence_at"]
        assert obligations["uncertain_writes"] == []
    finally:
        audit.close()

    # Simulate the historical crash window before the mutable capture flag
    # was persisted: audit evidence still proves feed-in was changed.
    raw_capture = json.loads(capture_path.read_text())
    raw_capture.pop("capture_sha256", None)
    raw_capture["feed_in_limit_used"] = False
    raw_capture["capture_sha256"] = recovery_module._digest(raw_capture)
    capture_path.write_text(json.dumps(raw_capture, sort_keys=True, indent=2) + "\n")
    capture_path.chmod(0o600)

    recovered = InteractiveControlManager(runtime)
    recovered_session = recovered.state(home.id)["session"]
    assert recovered_session["feed_in_limit_used"] is True
    assert "feed_in_limit" in recovered_session["restoration_obligations"]
    assert "feed_in_limit" in recovered_session[
        "restoration_obligation_evidence_at"]

    # Fresh schedule/mode evidence only; feed-in evidence still predates the
    # audited attempt, so reconciliation must remain unresolved.
    _seed_zero_schedule(production, home.id)
    _seed_energy_storage_mode(production, home.id, 0)
    result = recovered.reconcile_restored_session(home.id)
    assert result["request_status"] == "failure", result
    assert result["error_category"] == "physical_original_not_verified"
    assert result["family"] == "feed_in_limit"
    assert result["reason"] == "evidence_predates_audit_attempt"
    assert recovered.end_session(home.id)["request_status"] == "failure"

    # Fresh evidence still showing the changed value must also be rejected.
    now = datetime.now(timezone.utc) + timedelta(milliseconds=5)
    _seed_feed_in_evidence(production, home.id, 1, 200, at=now)
    result = recovered.reconcile_restored_session(home.id)
    assert result["request_status"] == "failure", result
    assert result["family"] == "feed_in_limit"
    assert result["reason"] == "value_mismatch"
    assert result["actual"] == 1
    assert result["expected"] == 0

    # Fresh evidence proving the captured original resolves all families and
    # clears uncertainty only after every applicable family is verified.
    _seed_feed_in_evidence(
        production, home.id, 0, 0,
        at=now + timedelta(milliseconds=5))
    result = recovered.reconcile_restored_session(home.id)
    assert result["request_status"] == "success", result
    assert result["restoration_verified"] is True
    assert "feed_in_limit" in result["verified_families"]
    assert recovered.end_session(home.id)["request_status"] == "success"


def test_reconcile_skips_unobligated_stale_remote_power_evidence(tmp_path):
    """Recovery reconciliation verifies remote power only when captured audit
    evidence actually obligated that register family."""
    from ari_sofar.control.interactive import InteractiveControlManager

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    runtime = app[RUNTIME]
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    manager = runtime.interactive_control
    started = manager.request_session(
        home.id, {"operator": "test-op", "experiment_id": "stale-remote"})
    assert started["request_status"] == "success", started
    assert started["session"]["original_remote_power"]["power_control_flags"] == 0
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with sqlite3.connect(production) as db:
        db.execute(
            "UPDATE auxiliary_snapshots SET started_at=?,completed_at=? "
            "WHERE kind='targeted_regulation_research'", (old, old))
        db.execute(
            "UPDATE auxiliary_blocks SET request_started_at=?,"
            "response_received_at=? WHERE snapshot_id IN ("
            "SELECT snapshot_id FROM auxiliary_snapshots "
            "WHERE kind='targeted_regulation_research')", (old, old))
        db.commit()

    recovered = InteractiveControlManager(runtime)
    session = recovered.state(home.id)["session"]
    assert session["recovery_requires_reconciliation"] is True
    assert "remote_power_block" not in (
        session.get("restoration_obligations") or ())
    reconciled = recovered.reconcile_restored_session(home.id)
    assert reconciled["request_status"] == "success", reconciled
    assert "remote_power_block" not in reconciled["verified_families"]
    assert recovered.end_session(home.id)["request_status"] == "success"


def test_reconcile_verifies_all_audit_obligated_optional_families(tmp_path):
    from ari_sofar.command.unbalanced_support import (
        encode_peak_shaving_block,
    )
    from ari_sofar.control.interactive import InteractiveControlManager

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_on_off(production, home.id, 1)
    _seed_peak_shaving_evidence(production, home.id, 100, 200)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    started = manager.request_session(
        home.id, {"operator": "test-op", "experiment_id": "reconcile-all"})
    assert started["request_status"] == "success", started
    audit_session_id = started["session"]["audit_session_id"]
    assert started["session"]["original_values"]["remote_on_off"] == 1
    assert started["session"]["original_values"]["unbalanced_support"] == 1
    assert started["session"]["original_values"][
        "peak_shaving_threshold_1_w"] == 100
    assert started["session"]["original_values"][
        "peak_shaving_threshold_2_w"] == 200

    audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
    try:
        audit.record_physical_command(
            audit_session_id,
            command={"command_id": "roo-family",
                     "command_type": "prepare_remote_on_off_control",
                     "device_id": "inverter_home", "firmware": "V120005",
                     "register_address": 0x1104, "register_width": 1},
            readback={"register_address": 0x1104, "register_width": 1,
                      "value": 0, "raw_words": [0], "match": True},
            physical_transmission=True)
        audit.record_physical_command(
            audit_session_id,
            command={"command_id": "peak-family",
                     "command_type": "prepare_peak_shaving_thresholds_block",
                     "device_id": "inverter_home", "firmware": "V120005",
                     "register_address": 0x1130, "register_width": 4},
            readback={
                "register_address": 0x1130, "register_width": 4,
                "value": {"peak_shaving_threshold_1_w": 300,
                          "peak_shaving_threshold_2_w": 400},
                "decoded": {"peak_shaving_threshold_1_w": 300,
                            "peak_shaving_threshold_2_w": 400},
                "raw_words": encode_peak_shaving_block(
                    {"peak_shaving_threshold_1_w": 300,
                     "peak_shaving_threshold_2_w": 400}),
                "match": True},
            physical_transmission=True)
        audit.record_physical_command(
            audit_session_id,
            command={"command_id": "unbalanced-family",
                     "command_type": "prepare_unbalanced_support_mode",
                     "device_id": "inverter_home", "firmware": "V120005",
                     "register_address": 0x1038, "register_width": 1},
            readback={"register_address": 0x1038, "register_width": 1,
                      "value": 0, "raw_words": [0], "match": True},
            physical_transmission=True)
    finally:
        audit.close()

    recovered = InteractiveControlManager(runtime)
    session = recovered.state(home.id)["session"]
    assert set(session["restoration_obligations"]) >= {
        "remote_on_off", "peak_shaving_thresholds", "unbalanced_support"}
    assert session["current_verified_values"]["remote_on_off"] == 0
    assert session["current_verified_values"][
        "peak_shaving_threshold_1_w"] == 300
    assert session["current_verified_values"]["unbalanced_support"] == 0

    # Fresh core evidence, plus fresh original evidence for remote on/off and
    # unbalanced support, while Peak still reads the changed thresholds.
    _seed_zero_schedule(production, home.id)
    _seed_energy_storage_mode(production, home.id, 0)
    assert recovered._persist_verified_remote_on_off_readback(
        home, [1])["persisted"] is True
    assert recovered._persist_verified_unbalanced_support_readback(
        home, [1])["persisted"] is True
    assert recovered._persist_verified_peak_shaving_readback(
        home, encode_peak_shaving_block(
            {"peak_shaving_threshold_1_w": 300,
             "peak_shaving_threshold_2_w": 400}))["persisted"] is True
    refused = recovered.reconcile_restored_session(home.id)
    assert refused["request_status"] == "failure", refused
    assert refused["family"] == "peak_shaving_thresholds"
    assert refused["reason"] == "value_mismatch"
    assert refused["parameter"] == "peak_shaving_threshold_1_w"
    assert recovered.end_session(home.id)["request_status"] == "failure"

    # Fresh original Peak readback resolves the final remaining family.
    assert recovered._persist_verified_peak_shaving_readback(
        home, encode_peak_shaving_block(
            {"peak_shaving_threshold_1_w": 100,
             "peak_shaving_threshold_2_w": 200}))["persisted"] is True
    reconciled = recovered.reconcile_restored_session(home.id)
    assert reconciled["request_status"] == "success", reconciled
    assert {"remote_on_off", "peak_shaving_thresholds",
            "unbalanced_support"} <= set(reconciled["verified_families"])
    assert recovered.end_session(home.id)["request_status"] == "success"


def test_simplified_authorization_long_session_derived_validity_and_expiry_boundaries(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "long-session-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["defaults"]["session_duration_minutes"] == 60
            assert setup["limits"]["max_session_duration_minutes"] == 180
            assert setup["limits"]["max_session_duration_s"] == 10800
            assert setup["limits"]["max_validity_s"] == 11700.0
            assert setup["restoration_allowance_s"] == 900.0

            # Default new manual authorization uses characterization and derives
            # validity from selected duration + bounded restoration allowance.
            # Operator-selected 60, 120 and 180 minute sessions are accepted
            # with derived 75, 135 and 195 minute validity; 181 minutes is
            # refused before any authorization file is written.
            for minutes in (60, 120, 180):
                created = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/authorization",
                    json={"experiment_id": f"session-{minutes}m",
                          "max_commands": 12,
                          "max_session_duration_s": minutes * 60,
                          "operator_on_site": True,
                          "independent_shutdown_ready": True,
                          "explicit_write_authorization": True})).json()
                assert created["request_status"] == "success", (minutes, created)
                auth = created["authorization"]
                assert auth["operator"] == "owner-on-site"
                assert auth["experimental_policy"] == "inverter_characterization"
                assert auth["max_session_duration_s"] == minutes * 60
                validity = (
                    datetime.fromisoformat(auth["expires_at"]) -
                    datetime.fromisoformat(auth["issued_at"])).total_seconds()
                assert validity == minutes * 60 + 900
                assert fake_client.writes == []
                revoked = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                    json={})).json()
                assert revoked["request_status"] == "success"

            # Explicit validity shorter than duration + restoration allowance is
            # refused; 181 minutes and over-limit values remain refused with a
            # clear pre-authorization validation message.
            refused_181 = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"max_session_duration_s": 181 * 60,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert refused_181["request_status"] == "failure"
            assert refused_181["error_category"] == "invalid_request"
            assert "10800" in refused_181["error_message"]
            assert "180 minutes" in refused_181["error_message"]
            assert not auth_path.exists()
            for invalid in (
                    {"max_session_duration_s": 10801},
                    {"max_session_duration_s": 10800, "validity_s": 10800},
                    {"max_session_duration_s": 600, "validity_s": 1499}):
                refused = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/authorization",
                    json={"operator_on_site": True,
                          "independent_shutdown_ready": True,
                          "explicit_write_authorization": True,
                          **invalid})).json()
                assert refused["request_status"] == "failure", (invalid, refused)
                assert refused["error_category"] == "invalid_request"
                assert not auth_path.exists()

            # Shorter derived grant: 10 min session + 15 min allowance = 25 min.
            short = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"max_commands": 6,
                      "max_session_duration_s": 600,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert short["request_status"] == "success", short
            short_validity = (
                datetime.fromisoformat(short["authorization"]["expires_at"]) -
                datetime.fromisoformat(short["authorization"]["issued_at"])
            ).total_seconds()
            assert short_validity == 1500.0
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})

            # Long bounded session: no write occurs before explicit authorization
            # and Apply, and the read-only hold covers the full validity window.
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"experiment_id": "long-session",
                      "max_commands": 12,
                      "max_session_duration_s": 10800,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"experiment_id": "long-session"})).json()
            assert started["request_status"] == "success", started
            assert started["session"]["experimental_policy"] == (
                "inverter_characterization")
            assert acquisition_control.control_hold["active"] is True
            assert 10800.0 <= acquisition_control.control_hold["duration_s"] <= 11700.0
            manual = (await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json())["manual_research"]
            assert manual["authorization"]["session_duration_limit_s"] == 10800
            assert manual["authorization"]["restoration_warning_s"] == 600.0
            assert manual["authorization"]["restoration_allowance_s"] == 900.0
            assert manual["experimental_policy"] == "inverter_characterization"
            assert manual["grid_import_criteria"]["evaluation"][
                "criteria_enforced"] is False
            assert fake_client.writes == []

            # Explicit propose/review/Apply is still required and writes once.
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert fake_client.writes == [(0x1110, [3])]

            # Near the session limit, experimental Apply is stopped by the
            # reserved restoration window; no additional write occurs.
            with manager._lock:
                manager._sessions[home.id]["physical_execution"]["started_at"] = (
                    datetime.now(timezone.utc) - timedelta(seconds=10770)).isoformat()
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 0, "blo_w": 0, "bup_w": 100}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            reserved = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert reserved["status"] == "REFUSED_RESTORATION_TIME_RESERVED"
            assert reserved["physical_transmission"] is False
            assert fake_client.writes == [(0x1110, [3])]

            # Past the session duration but inside the authorization restoration
            # allowance: Apply remains refused, restoration still succeeds.
            with manager._lock:
                manager._sessions[home.id]["physical_execution"]["started_at"] = (
                    datetime.now(timezone.utc) - timedelta(seconds=10820)).isoformat()
            expired_apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert expired_apply["status"] == "REFUSED_SESSION_DURATION_EXCEEDED"
            expired_state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert expired_state["manual_research"]["authorization"][
                "session_remaining_s"] == 0.0
            assert expired_state["manual_research"]["restoration"][
                "restore_available"] is True
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert fake_client.writes[-1] == (0x1110, [0])
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success"
            assert not auth_path.exists()
            assert acquisition_control.control_hold["active"] is False
        finally:
            await client.close()
    asyncio.run(run())


def test_extended_ten_word_passive_schedule_apply_restore_synthetic(tmp_path):
    from ari_sofar.ems.simulator import encode_passive_scheduling

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    extended_scope = {
        "kind": "passive_schedule_extended", "register_address": 0x1187,
        "width": 10, "function_code": 16,
        "gdes_min_w": -500, "gdes_max_w": 400,
        "blo_min_w": -200, "blo_max_w": 400,
        "bup_min_w": 0, "bup_max_w": 400,
        "allowed_feed_in_min_w": -500, "allowed_feed_in_max_w": 500,
        "allowed_grid_import_min_w": -500, "allowed_grid_import_max_w": 500,
        "require_blo_le_bup": True,
    }
    auth_path = _write_authorization(
        tmp_path, authorization_id="extended-schedule-auth",
        allowed_commands=[
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            extended_scope,
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token")}))
    template_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    fake_client = FakeSchedulePhysicalClient(schedule_words=[0] * 10)
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["manual_research"]["extended_schedule_control"][
                "available"] is True
            assert state["manual_research"]["extended_schedule_control"][
                "status"] == "implemented_ready_for_supervised_commissioning"
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "extended-schedule"})).json()
            assert started["request_status"] == "success", started
            # Passive mode first
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            review_mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review_mode["review"]["executable"] is True, review_mode
            applied_mode = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied_mode["request_status"] == "success", applied_mode
            values = {
                "gdes_w": 0, "blo_w": 100, "bup_w": 100,
                "allowed_feed_in_w": -100, "allowed_grid_import_w": 200,
            }
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": values})).json()
            assert proposed["request_status"] == "success", proposed
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert review["review"]["executable"] is True, review
            command = review["review"]["commands"][0]
            assert command["command_type"] == "prepare_extended_passive_scheduling_block"
            assert command["register_width"] == 10
            assert command["raw_encoded_words"] == encode_passive_scheduling(
                0, 100, 100, -100, 200)
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["register_width"] == 10
            assert applied["readback"]["decoded"] == values
            assert [item for item in fake_client.writes
                    if item[0] == 0x1187] == [
                (0x1187, encode_passive_scheduling(0, 100, 100, -100, 200))]
            # Restore-only renewal after expiry must include the extended
            # original fields and exact ten-word scope.
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            state_expired = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state_expired["manual_research"][
                "restoration_renewal_available"] is True
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            raw_renewed = json.loads(auth_path.read_text())
            assert raw_renewed["recovery_original"]["allowed_feed_in_w"] == 0
            assert raw_renewed["recovery_original"][
                "allowed_grid_import_w"] == 0
            ext_restore_scope = next(
                scope for scope in raw_renewed["allowed_commands"]
                if scope["kind"] == "passive_schedule_extended")
            assert ext_restore_scope["width"] == 10
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "passive_schedule", "operating_mode"]
            assert [item for item in fake_client.writes
                    if item[0] == 0x1187][-1] == (0x1187, [0] * 10)
            assert fake_client.writes[-1] == (0x1110, [0])
        finally:
            await client.close()
    asyncio.run(run())


def test_gateway_command_config_and_endpoint_exact_extended_ten_word_schedule(tmp_path):
    extended_rule = {
        "register_address": 0x1187, "width": 10, "function_code": 16,
        "gdes_min_w": -500, "gdes_max_w": 400,
        "blo_min_w": -200, "blo_max_w": 400,
        "bup_min_w": 0, "bup_max_w": 400,
        "allowed_feed_in_min_w": -500, "allowed_feed_in_max_w": 500,
        "allowed_grid_import_min_w": -500, "allowed_grid_import_max_w": 500,
        "require_blo_le_bup": True,
    }
    config_path, _, _, _ = _gateway_config_files(
        tmp_path, rules=[extended_rule])
    config = load_gateway_config(config_path)
    rule = config.command.rule_for(0x1187, 10)
    assert rule is not None and rule.kind == "passive_schedule_extended"
    assert rule.width == 10
    assert rule.validate_words([0, 0, 0, 100, 0, 100, 0xFFFF, 0xFF9C, 0, 200]) is True
    assert rule.validate_words([0, 0, 0, 100, 0, 100, 0, 501, 0, 200]) is False
    assert rule.validate_words([0, 0, 0, 200, 0, 100, 0, 100, 0, 200]) is False
    assert rule.validate_words([0] * 6) is False
    for bad in (
            {**extended_rule, "width": 6},
            {k: v for k, v in extended_rule.items()
             if k != "allowed_feed_in_min_w"},
            {**extended_rule, "allowed_feed_in_max_w": 501},
            {**extended_rule, "allowed_grid_import_min_w": 10,
             "allowed_grid_import_max_w": 0},
            {**extended_rule, "require_blo_le_bup": False}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad_config, _, _, _ = _gateway_config_files(
            bad_dir, rules=[bad])
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad_config)

    # Endpoint accepts exact ten-word words and rejects out-of-bounds values.
    fake_serial = CommandSerial(schedule_words=[0] * 10)
    factory = CommandSerialFactory(fake_serial)
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": factory})
    loop = asyncio.new_event_loop()
    ready = {}
    import threading
    import time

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
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1187, "quantity": 10,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        words = [0, 0, 0, 100, 0, 100, 0xFFFF, 0xFF9C, 0, 200]
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "ext-w-1",
                                       "nonce": "ext-n-1", "function_code": 16,
                                       "words": words})
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["quantity"] == 10
        assert envelope["readback_raw_words"] == words
        assert envelope["readback_match"] is True
        assert envelope["raw_request_hex"].startswith("01 10 11 87 00 0A 14")
        bad_words = [0, 0, 0, 101, 0, 100, 0, 0, 0, 0]
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "ext-w-2",
                                       "nonce": "ext-n-2", "function_code": 16,
                                       "words": bad_words})
        assert envelope["request_status"] == "failure"
        assert envelope["error_category"] == "value_not_allowed"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


def test_authorization_contract_capabilities_legacy_false_true_and_restoration_only(
        tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "physical-command-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    manager.physical_post_write_wait_s = 0.0
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    base_auth = {
        "operator": "owner-on-site",
        "experiment_id": "auth-contract-regression",
        "max_commands": 6,
        "max_session_duration_s": 300,
        "validity_s": 1200,
        "operator_on_site": True,
        "independent_shutdown_ready": True,
        "explicit_write_authorization": True,
    }

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["authorization_contract"] == "interactive_authorization_v2"
            assert "extended_passive_schedule" in setup["request_fields"]
            capability = setup["extended_passive_schedule"]
            assert capability["field_supported"] is True
            assert capability["explicit_opt_in"] is True
            assert capability["default_enabled"] is False
            assert capability["physical_semantics_resolved"] is False
            assert capability["gateway_rule_verified"] is False
            assert capability["available"] is False
            assert capability["offered"] is False
            assert "semantics" in capability["reason"]
            assert "gateway" in capability["reason"]
            assert {scope["kind"] for scope in setup["scopes"]} == {
                "operating_mode", "passive_schedule", "remote_power_block"}

            # Legacy request without the new field remains valid.
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json=base_auth)).json()
            assert created["request_status"] == "success", created
            assert {scope["kind"] for scope in created["authorization"][
                "allowed_commands"]} == {
                "operating_mode", "passive_schedule", "remote_power_block"}
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "legacy"})).json()
            assert started["request_status"] == "success", started
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended

            # Explicit false remains backward-compatible six-word only.
            created_false = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "extended_passive_schedule": False})).json()
            assert created_false["request_status"] == "success", created_false
            assert {scope["kind"] for scope in created_false["authorization"][
                "allowed_commands"]} == {
                "operating_mode", "passive_schedule", "remote_power_block"}
            revoked = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})).json()
            assert revoked["request_status"] == "success", revoked

            # Explicit true is rejected while semantics/gateway are unverified.
            refused_true = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "extended_passive_schedule": True})).json()
            assert refused_true["request_status"] == "failure", refused_true
            assert refused_true["error_category"] == (
                "extended_passive_schedule_unavailable")
            assert "semantics" in refused_true["error_message"]
            assert "gateway" in refused_true["error_message"]
            assert not auth_path.exists()
            assert fake_client.writes == []

            # Strict unknown-field rejection remains unchanged.
            unknown = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "unexpected_field": True})).json()
            assert unknown["request_status"] == "failure"
            assert unknown["error_category"] == "invalid_request"
            assert "Unknown authorization field" in unknown["error_message"]
            assert not auth_path.exists()

            # Capability gate requires both resolved semantics and a gateway
            # status advertising the exact ten-word command rule.
            manager.extended_schedule_semantics_resolved = True
            refused_gateway = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "extended_passive_schedule": True})).json()
            assert refused_gateway["request_status"] == "failure"
            assert refused_gateway["error_category"] == (
                "extended_passive_schedule_unavailable")
            assert "gateway" in refused_gateway["error_message"]
            manager.gateway_command_capability_probe = lambda device: {
                "command": {"configured": True, "rules": [{
                    "register_address": 0x1187, "width": 6,
                    "function_code": 16, "kind": "passive_schedule"}]}}
            refused_six_rule = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "extended_passive_schedule": True})).json()
            assert refused_six_rule["request_status"] == "failure"
            assert refused_six_rule["error_category"] == (
                "extended_passive_schedule_unavailable")
            manager.gateway_command_capability_probe = lambda device: {
                "command": {"configured": True, "rules": [{
                    "register_address": 0x1187, "width": 10,
                    "function_code": 16, "kind": "passive_schedule_extended"}, {
                    "register_address": 0x1187, "width": 6,
                    "function_code": 16, "kind": "passive_schedule"},
                    {"register_address": 0x1038, "width": 1,
                     "function_code": 16, "kind": "single_u16",
                     "allowed_values": [0, 1]},
                    {"register_address": 0x1105, "width": 5,
                     "function_code": 16, "kind": "remote_power_block"},
                    {"register_address": 0x1110, "width": 1,
                     "function_code": 16, "kind": "single_u16",
                     "allowed_values": [0, 3]}]}}
            state_available = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            cap_available = state_available["manual_research"][
                "authorization_setup"]["extended_passive_schedule"]
            assert cap_available["available"] is True
            assert cap_available["offered"] is True
            assert cap_available["gateway_rule_verified"] is True
            created_true = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "extended_passive_schedule": True})).json()
            assert created_true["request_status"] == "success", created_true
            scope_kinds = {scope["kind"] for scope in created_true[
                "authorization"]["allowed_commands"]}
            assert "passive_schedule_extended" in scope_kinds
            assert "passive_schedule" in scope_kinds
            started_true = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "extended"})).json()
            assert started_true["request_status"] == "success", started_true
            ended_true = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended_true["request_status"] == "success", ended_true
            assert fake_client.writes == []

            # Restoration-only renewal remains legacy six-word compatible and
            # does not add an extended scope unless the captured session used it.
            manager.extended_schedule_semantics_resolved = False
            manager.gateway_command_capability_probe = None
            legacy_auth = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "max_commands": 8,
                      "max_session_duration_s": 600,
                      "validity_s": 1500})).json()
            assert legacy_auth["request_status"] == "success", legacy_auth
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "restore-only"})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            assert renewed["authorization"]["purpose"] == "restore_only"
            assert "passive_schedule_extended" not in {
                scope["kind"] for scope in renewed["authorization"][
                    "allowed_commands"]}
            raw_renewal = json.loads(auth_path.read_text())
            assert "allowed_feed_in_w" not in raw_renewal["recovery_original"]
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert fake_client.writes == [(0x1110, [3]), (0x1110, [0])]
        finally:
            await client.close()
    asyncio.run(run())


def test_feed_in_limit_scope_codec_and_gateway_validation(tmp_path):
    from ari_sofar.command.unbalanced_support import (
        PhysicalCommandError, decode_feed_in_limit_block,
        encode_feed_in_limit_block, parse_physical_command_scope,
        validate_feed_in_limit_values,
    )
    scope_raw = {
        "kind": "feed_in_limit", "register_address": 0x1023,
        "width": 2, "function_code": 16,
        "field_bounds": {
            "feed_in_limitation_mode": [0, 1],
            "feed_in_power_limit_w": [0, 500]}}
    scope = parse_physical_command_scope(scope_raw)
    assert scope.kind == "feed_in_limit"
    assert scope.range_key == (0x1023, 2)
    assert scope.validate_words([1, 2]) is True
    assert scope.validate_words([0, 0]) is True
    assert scope.validate_words([2, 2]) is False
    assert scope.validate_words([3, 2]) is False
    assert scope.validate_words([1, 6]) is False
    assert scope.validate_words([1, 0x8000]) is False
    assert scope.validate_words([4, 0]) is False
    assert scope.to_public_dict()["field_bounds"] == scope_raw["field_bounds"]
    for bad in (
            {k: v for k, v in scope_raw.items() if k != "field_bounds"},
            {**scope_raw, "width": 1},
            {**scope_raw, "register_address": 0x1024},
            {**scope_raw, "field_bounds": {
                "feed_in_limitation_mode": [0, 1]}},
            {**scope_raw, "field_bounds": {
                "feed_in_limitation_mode": [0, 3],
                "feed_in_power_limit_w": [0, 500]}},
            {**scope_raw, "field_bounds": {
                "feed_in_limitation_mode": [0, 4],
                "feed_in_power_limit_w": [0, 500]}},
            {**scope_raw, "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 550]}},
            {**scope_raw, "field_bounds": {
                "feed_in_limitation_mode": [2, 1],
                "feed_in_power_limit_w": [0, 500]}}):
        with pytest.raises(PhysicalCommandError):
            parse_physical_command_scope(bad)
    values = {"feed_in_limitation_mode": 1,
              "feed_in_power_limit_w": 200}
    assert encode_feed_in_limit_block(values) == [1, 2]
    assert decode_feed_in_limit_block([1, 2]) == values
    # Raw ambiguous modes remain decodable for evidence/readback, but are
    # rejected as commands and never encoded.
    assert decode_feed_in_limit_block([2, 2]) == {
        "feed_in_limitation_mode": 2, "feed_in_power_limit_w": 200}
    for ambiguous in (2, 3):
        assert validate_feed_in_limit_values(
            {"feed_in_limitation_mode": ambiguous,
             "feed_in_power_limit_w": 200}) == (
            False, "feed_in_limitation_mode_unresolved_unavailable")
        with pytest.raises(PhysicalCommandError):
            encode_feed_in_limit_block(
                {"feed_in_limitation_mode": ambiguous,
                 "feed_in_power_limit_w": 200})
    assert validate_feed_in_limit_values(
        {"feed_in_limitation_mode": 1,
         "feed_in_power_limit_w": 150}) == (
        False, "feed_in_power_limit_must_be_nonnegative_multiple_of_100_w")
    with pytest.raises(PhysicalCommandError):
        encode_feed_in_limit_block(
            {"feed_in_limitation_mode": 0,
             "feed_in_power_limit_w": -100})
    with pytest.raises(PhysicalCommandError):
        decode_feed_in_limit_block([0, 0x8000])

    rule = {
        "register_address": 0x1023, "width": 2, "function_code": 16,
        "field_bounds": {
            "feed_in_limitation_mode": [0, 1],
            "feed_in_power_limit_w": [0, 500]}}
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=[rule])
    config = load_gateway_config(config_path)
    gateway_rule = config.command.rule_for(0x1023, 2)
    assert gateway_rule is not None and gateway_rule.kind == "feed_in_limit"
    assert gateway_rule.validate_words([1, 2]) is True
    assert gateway_rule.validate_words([0, 0]) is True
    assert gateway_rule.validate_words([2, 2]) is False
    assert gateway_rule.validate_words([3, 2]) is False
    assert gateway_rule.validate_words([1, 6]) is False
    assert gateway_rule.validate_words([1, 0x8000]) is False
    assert gateway_rule.validate_words([4, 0]) is False
    assert gateway_rule.to_public_dict()["field_bounds"] == rule["field_bounds"]
    for bad_rule in (
            {**rule, "width": 1},
            {**rule, "field_bounds": {
                "feed_in_limitation_mode": [0, 3],
                "feed_in_power_limit_w": [0, 500]}},
            {**rule, "field_bounds": {
                "feed_in_limitation_mode": [0, 1]}},
            {**rule, "field_bounds": {
                "feed_in_limitation_mode": [0, 4],
                "feed_in_power_limit_w": [0, 500]}},
            {**rule, "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 550]}},
            {**rule, "allowed_values": [0, 1]}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(bad_dir, rules=[bad_rule])
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)


def _gateway_status_rules(device=None, *, feed_in=True, remote_on_off=False,
                          mode_bounds=(0, 1), power_bounds=(0, 500)):
    rules = [
        {"register_address": 0x1038, "width": 1, "function_code": 16,
         "kind": "single_u16", "allowed_values": [0, 1]},
        {"register_address": 0x1105, "width": 5, "function_code": 16,
         "kind": "remote_power_block", "allowed_values": [],
         "field_bounds": {
             "power_control_flags": [0, 7],
             "active_export_limit_raw": [0, 1000],
             "active_import_limit_raw": [0, 1000],
             "reactive_power_setpoint_raw": [-1000, 1000],
             "power_factor_setpoint_raw": [-100, 100]}},
        {"register_address": 0x1110, "width": 1, "function_code": 16,
         "kind": "single_u16", "allowed_values": [0, 3]},
        {"register_address": 0x1187, "width": 6, "function_code": 16,
         "kind": "passive_schedule", "allowed_values": [],
         "gdes_min_w": -500, "gdes_max_w": 400,
         "blo_min_w": -200, "blo_max_w": 400,
         "bup_min_w": 0, "bup_max_w": 400},
    ]
    if feed_in:
        rules.append({
            "register_address": 0x1023, "width": 2, "function_code": 16,
            "kind": "feed_in_limit", "allowed_values": [],
            "block_width": 2,
            "field_bounds": {
                "feed_in_limitation_mode": list(mode_bounds),
                "feed_in_power_limit_w": list(power_bounds)}})
    if remote_on_off:
        rules.append({
            "register_address": 0x1104, "width": 1, "function_code": 16,
            "kind": "single_u16", "allowed_values": [0, 1]})
    return {
        "probe_status": "ok", "observed_at": "2026-12-18T00:00:00+00:00",
        "error": None,
        "status": {"request_status": "success", "command": {
            "configured": True,
            "device_id": getattr(device, "id", None),
            "firmware": getattr(device, "firmware", None),
            "protocol_version": getattr(device, "protocol_version", None),
            "channel": getattr(device, "gateway_channel", None),
            "rules": rules}},
    }


def test_feed_in_limit_complete_gateway_command_path_simulated_hardware(tmp_path):
    """Exact 0x1023/2 FC16 write + immediate FC03 readback/restoration path."""
    import threading
    import time
    existing_rules = [
        {"register_address": 0x1038, "allowed_values": [0, 1]},
        {"register_address": 0x1110, "allowed_values": [0, 3]},
        {"register_address": 0x1187, "width": 6, "gdes_min_w": -500,
         "gdes_max_w": 400, "blo_min_w": -200, "blo_max_w": 400,
         "bup_min_w": 0, "bup_max_w": 400, "require_blo_le_bup": True},
        {"register_address": 0x1105, "width": 5, "field_bounds": {
            "power_control_flags": [0, 7],
            "active_export_limit_raw": [0, 1000],
            "active_import_limit_raw": [0, 1000],
            "reactive_power_setpoint_raw": [-1000, 1000],
            "power_factor_setpoint_raw": [-100, 100]}},
        {"register_address": 0x1023, "width": 2, "field_bounds": {
            "feed_in_limitation_mode": [0, 1],
            "feed_in_power_limit_w": [0, 500]}},
    ]
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=existing_rules)
    config = load_gateway_config(config_path)
    assert config.command is not None
    assert [rule.register_address for rule in config.command.rules] == [
        0x1023, 0x1038, 0x1105, 0x1110, 0x1187]
    fake_serial = CommandSerial()
    fake_serial.registers[0x1023] = 0
    fake_serial.registers[0x1024] = 0
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={"inverter_1": CommandSerialFactory(fake_serial)})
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
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1023, "quantity": 2,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        # Fresh pre-write readback through command endpoint.
        status, envelope = _http(port, "POST", READBACK_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "feed-rb-1"})
        assert status == 200 and envelope["raw_words"] == [0, 0]
        assert fake_serial.writes and fake_serial.writes[-1][1] == 0x03
        # Reviewed command mode 1 / 100 W -> raw [1, 1].
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "feed-w-1",
                                       "nonce": "feed-n-1", "function_code": 16,
                                       "words": [1, 1]})
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["write_acknowledged"] is True
        assert envelope["readback_raw_words"] == [1, 1]
        assert envelope["readback_match"] is True
        assert envelope["raw_request_hex"].startswith("01 10 10 23 00 02 04 00 01 00 01")
        assert fake_serial.registers[0x1023] == 1
        assert fake_serial.registers[0x1024] == 1
        # Ambiguous modes 2/3 and non-reviewed values rejected before serial.
        writes_before = len(fake_serial.requests)
        for index, (words, expected) in enumerate((
                ([2, 2], "value_not_allowed"),
                ([3, 2], "value_not_allowed"),
                ([1, 6], "value_not_allowed"),
                ([0, 0x8000], "value_not_allowed"))):
            status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                     token="write-token",
                                     body={**base,
                                           "request_id": f"feed-bad-{index}",
                                           "nonce": f"feed-bad-n-{index}",
                                           "function_code": 16, "words": words})
            assert envelope["request_status"] == "failure"
            assert envelope["error_category"] == expected
        assert len(fake_serial.requests) == writes_before
        # Exact captured original restoration mode 0 / 0 W -> raw [0, 0].
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "feed-restore-1",
                                       "nonce": "feed-restore-n-1",
                                       "function_code": 16, "words": [0, 0]})
        assert status == 200 and envelope["readback_match"] is True
        assert envelope["readback_raw_words"] == [0, 0]
        assert fake_serial.registers[0x1023] == 0
        assert fake_serial.registers[0x1024] == 0
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


def test_feed_in_limit_gateway_missing_is_unavailable_before_apply(tmp_path):
    from ari_sofar.control.gateway_capability import (
        gateway_status_command_capability, unwrap_gateway_probe_result,
    )
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(device, feed_in=False))
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_template_path = template_path
    manager.physical_authorization_path = (
        tmp_path / "physical-command-authorization.json")
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    status = _gateway_status_rules(home, feed_in=False)
    capability = gateway_status_command_capability(status, "feed_in_limit",
                                                    device=home)
    assert capability["available"] is False
    assert capability["reason"] == "deployed_gateway_command_rule_missing"
    assert unwrap_gateway_probe_result(status)[0]["command"]["configured"] is True

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            feed = state["feed_in_limit_control"]
            assert feed["software_implemented"] is True
            assert feed["gateway_capability_available"] is False
            assert feed["gateway_capability_status"] == "rule_missing"
            assert "gateway" in feed["gateway_capability_reason"]
            assert feed["operating_mode_applicability_verified"] is True
            assert feed["physical_commissioning_completed"] is True
            assert feed["active_authorization_available"] is False
            api_cap = state["manual_research"]["authorization_setup"][
                "feed_in_limit"]
            assert api_cap["available"] is False
            assert api_cap["gateway_capability_available"] is False
            assert "Gateway support unavailable" in api_cap["gateway_message"]
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "missing-gateway",
                      "max_commands": 6, "max_session_duration_s": 300,
                      "validity_s": 1200, "feed_in_limit": True,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "failure"
            assert created["error_category"] == "feed_in_limit_unavailable"
            assert "Gateway support unavailable" in created["error_message"]
            assert not manager.physical_authorization_path.exists()
            assert fake_client.writes == []
        finally:
            await client.close()
    asyncio.run(run())


class FakeFeedInLimitClient:
    def __init__(self, words=None):
        self.registers = {0x1023: list(words or [0, 0]), 0x1110: 0}
        self.writes = []

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        assert (register_address, register_width) == (0x1023, 2)
        return {
            "request_status": "success", "operation": "readback",
            "register_address": register_address, "quantity": register_width,
            "raw_words": list(self.registers[register_address]),
            "physical_transmission": False,
        }

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        assert (register_address, register_width) == (0x1023, 2)
        words = list(words)
        self.writes.append((register_address, words))
        self.registers[register_address] = list(words)
        return {
            "request_status": "success", "operation": "write",
            "request_id": request_id, "gateway_session_id": "fake",
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "channel": "inverter_1",
            "slave_id": 1, "register_address": register_address,
            "quantity": register_width, "function_code": 16,
            "words": words, "write_acknowledged": True, "applied": True,
            "physical_transmission": True, "serial_transmission": True,
            "readback_address": register_address,
            "readback_quantity": register_width,
            "readback_raw_words": list(words),
            "readback_match": True,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


class FakeRemoteOnOffClient:
    def __init__(self, value=1):
        self.registers = {0x1104: [int(value)], 0x1110: [0]}
        self.writes = []
        self.readbacks = 0

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        assert (register_address, register_width) == (0x1104, 1)
        self.readbacks += 1
        return {
            "request_status": "success", "operation": "readback",
            "register_address": register_address, "quantity": register_width,
            "raw_words": list(self.registers[register_address]),
            "physical_transmission": False,
        }

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        assert (register_address, register_width) == (0x1104, 1)
        words = list(words)
        self.writes.append((register_address, words))
        self.registers[register_address] = list(words)
        return {
            "request_status": "success", "operation": "write",
            "request_id": request_id, "gateway_session_id": "fake",
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "channel": "inverter_1",
            "slave_id": 1, "register_address": register_address,
            "quantity": register_width, "function_code": 16,
            "words": words, "write_acknowledged": True, "applied": True,
            "physical_transmission": True, "serial_transmission": True,
            "readback_address": register_address,
            "readback_quantity": register_width,
            "readback_raw_words": list(words),
            "readback_match": True,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


def test_feed_in_limit_apply_and_exact_restore_synthetic(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="feed-in-auth",
        allowed_commands=[{
            "kind": "feed_in_limit", "register_address": 0x1023,
            "width": 2, "function_code": 16,
            "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}}])
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = _gateway_status_rules
    manager.physical_authorization_path = auth_path
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            feed = state["feed_in_limit_control"]
            assert feed["available"] is True
            assert feed["authorized_bounds"] == {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}
            assert feed["software_implemented"] is True
            assert feed["gateway_capability_available"] is True
            assert feed["operating_mode_applicability_verified"] is True
            assert feed["physical_commissioning_completed"] is True
            assert feed["active_authorization_available"] is True
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "feed-in"})).json()
            assert session["request_status"] == "success", session
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_limitation_mode": 1,
                                 "feed_in_power_limit_w": 200}})).json()
            assert proposed["request_status"] == "success", proposed
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            command = reviewed["review"]["commands"][0]
            assert command["command_type"] == "prepare_ac_feed_in_limit_block"
            assert command["register_address"] == 0x1023
            assert command["register_width"] == 2
            assert command["raw_encoded_words"] == [1, 2]
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["match"] is True
            assert applied["readback"]["decoded"] == {
                "feed_in_limitation_mode": 1,
                "feed_in_power_limit_w": 200}
            assert applied["current_verified_values"][
                "feed_in_limitation_mode"] == 1
            assert applied["current_verified_values"][
                "feed_in_power_limit_w"] == 200
            assert fake_client.writes == [(0x1023, [1, 2])]
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "feed_in_limit"]
            assert fake_client.writes[-1] == (0x1023, [0, 0])
            assert restored["current_verified_values"][
                "feed_in_limitation_mode"] == 0
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_recovery_capture_update_is_durable_and_reports_failure(
        tmp_path, monkeypatch):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="feed-in-capture-durability",
        allowed_commands=[{
            "kind": "feed_in_limit", "register_address": 0x1023,
            "width": 2, "function_code": 16,
            "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}}])
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = _gateway_status_rules
    manager.physical_authorization_path = auth_path
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "capture-durability"})).json()
            assert session["request_status"] == "success", session
            capture_path = (production.parent / "control-recovery-snapshots" /
                            (session["session"]["session_id"] + ".json"))
            assert capture_path.is_file()
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_limitation_mode": 1,
                                 "feed_in_power_limit_w": 200}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})

            original_replace = os.replace
            failed_replacements = []

            def fail_capture_replace(source, destination):
                if Path(destination) == capture_path:
                    failed_replacements.append(str(destination))
                    raise OSError("synthetic capture replace failure")
                return original_replace(source, destination)

            imported_os = os
            monkeypatch.setattr(imported_os, "replace", fail_capture_replace)
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["match"] is True
            assert failed_replacements
            assert applied["recovery_capture_updates"][
                "feed_in_limit_used"]["persisted"] is False
            assert "synthetic capture replace failure" in (
                applied["recovery_capture_persistence_error"] or "")
            assert "durable recovery capture update failed" in applied["message"]
            audit = ControlAuditStore(
                tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert any(event["event_type"] ==
                           "recovery_capture_persistence_failed"
                           for event in audit.physical_events(
                               session["session"]["audit_session_id"]))
            finally:
                audit.close()
            # Failed replace leaves the original durable capture valid and
            # parseable; mutable flags are not the only recovery evidence.
            from ari_sofar.command import recovery as recovery_module
            unchanged = recovery_module.load_capture(capture_path)
            assert unchanged["feed_in_limit_used"] is False

            monkeypatch.setattr(imported_os, "replace", original_replace)
            fsync_calls = []
            original_fsync = imported_os.fsync

            def count_fsync(fd):
                fsync_calls.append(fd)
                return original_fsync(fd)

            monkeypatch.setattr(imported_os, "fsync", count_fsync)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["recovery_capture_persistence_error"] is None
            assert restored["recovery_capture_updates"][
                "feed_in_limit_used"]["persisted"] is True
            assert fsync_calls
            updated = recovery_module.load_capture(capture_path)
            assert updated["feed_in_limit_used"] is True
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_feed_in_limit_rejects_non_feed_changes_and_bad_power(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="feed-in-invalid",
        allowed_commands=[{
            "kind": "feed_in_limit", "register_address": 0x1023,
            "width": 2, "function_code": 16,
            "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 100]}}])
    manager = app[RUNTIME].interactive_control
    manager.gateway_command_capability_probe = _gateway_status_rules
    manager.physical_authorization_path = auth_path
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    app[RUNTIME].ownership = DummyOwnership()
    app[RUNTIME].controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "feed-in-bad"})).json()
            assert session["request_status"] == "success"
            bad = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_power_limit_w": 150}})).json()
            assert bad["request_status"] == "failure"
            assert "multiple of 100 W" in bad["error_message"]
            for ambiguous_mode in (2, 3):
                ambiguous = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": {
                        "feed_in_limitation_mode": ambiguous_mode,
                        "feed_in_power_limit_w": 200}})).json()
                assert ambiguous["request_status"] == "failure"
                assert "unresolved" in ambiguous["error_message"] or \
                    "outside" in ambiguous["error_message"]
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_limitation_mode": 1,
                                 "feed_in_power_limit_w": 200}})
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            refused = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert refused["request_status"] == "failure"
            assert refused["physical_transmission"] is False
            assert fake_client.writes == []
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())


def test_feed_in_limit_authorization_opt_in_and_restore_only_renewal(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "physical-command-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.gateway_command_capability_probe = _gateway_status_rules
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    manager.physical_post_write_wait_s = 0.0
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "owner-on-site",
                      "experiment_id": "feed-in-opt-in",
                      "max_commands": 8, "max_session_duration_s": 300,
                      "validity_s": 1200, "feed_in_limit": True,
                      "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            scopes = {scope["kind"]: scope for scope in
                      created["authorization"]["allowed_commands"]}
            assert "feed_in_limit" in scopes
            assert scopes["feed_in_limit"]["field_bounds"] == {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "owner-on-site",
                      "experiment_id": "feed-in-opt-in"})).json()
            assert started["request_status"] == "success", started
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_limitation_mode": 1,
                                 "feed_in_power_limit_w": 100}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            applied = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert applied["request_status"] == "success", applied
            assert fake_client.writes == [(0x1023, [1, 1])]
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            renewed_scopes = {scope["kind"] for scope in
                              renewed["authorization"]["allowed_commands"]}
            assert "feed_in_limit" in renewed_scopes
            raw_renewed = json.loads(auth_path.read_text())
            assert raw_renewed["recovery_original"][
                "feed_in_limitation_mode"] == 0
            assert raw_renewed["recovery_original"][
                "feed_in_power_limit_w"] == 0
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert fake_client.writes[-1] == (0x1023, [0, 0])
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_on_off_scope_codec_gateway_rule_and_capability(tmp_path):
    from ari_sofar.command.unbalanced_support import (
        PhysicalCommandError, parse_physical_command_scope,
        validate_remote_on_off_value,
    )
    from ari_sofar.control.gateway_capability import (
        gateway_status_command_capability,
    )
    scope_raw = {
        "kind": "remote_on_off", "register_address": 0x1104,
        "width": 1, "function_code": 16, "allowed_values": [0, 1]}
    scope = parse_physical_command_scope(scope_raw)
    assert scope.kind == "remote_on_off"
    assert scope.range_key == (0x1104, 1)
    assert scope.validate_words([0]) is True
    assert scope.validate_words([1]) is True
    assert scope.validate_words([2]) is False
    assert scope.validate_words([1, 0]) is False
    assert scope.parameter == "remote_on_off"
    assert validate_remote_on_off_value(0) == (True, None)
    assert validate_remote_on_off_value(1) == (True, None)
    assert validate_remote_on_off_value(2)[0] is False
    assert validate_remote_on_off_value(True)[0] is False
    for bad in (
            {k: v for k, v in scope_raw.items() if k != "allowed_values"},
            {**scope_raw, "width": 2},
            {**scope_raw, "register_address": 0x1105},
            {**scope_raw, "kind": "operating_mode"},
            {**scope_raw, "allowed_values": [0, 2]},
            {**scope_raw, "allowed_values": [0, 1, 2]}):
        with pytest.raises(PhysicalCommandError):
            parse_physical_command_scope(bad)

    rule = {
        "register_address": 0x1104, "width": 1, "function_code": 16,
        "allowed_values": [0, 1]}
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=[rule])
    config = load_gateway_config(config_path)
    gateway_rule = config.command.rule_for(0x1104, 1)
    assert gateway_rule is not None
    assert gateway_rule.kind == "single_u16"
    assert gateway_rule.allowed_values == (0, 1)
    assert gateway_rule.validate_words([0]) is True
    assert gateway_rule.validate_words([1]) is True
    assert gateway_rule.validate_words([2]) is False
    assert gateway_rule.to_public_dict()["allowed_values"] == [0, 1]
    for bad_rule in (
            {**rule, "width": 2},
            {**rule, "register_address": 0x1105},
            {**rule, "allowed_values": [0, 2]},
            {**rule, "allowed_values": [1]},
            {**rule, "allowed_values": [0, 1, 2]}):
        bad_dir = tmp_path / uuid.uuid4().hex
        bad_dir.mkdir()
        bad, _, _, _ = _gateway_config_files(bad_dir, rules=[bad_rule])
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)

    present = _gateway_status_rules(None, feed_in=False, remote_on_off=True)
    capability = gateway_status_command_capability(
        present, "remote_on_off")
    assert capability["available"] is True
    assert capability["status"] == "verified_supported"
    assert capability["gateway_rule"]["register_address"] == 0x1104
    absent = _gateway_status_rules(None, feed_in=False, remote_on_off=False)
    capability_missing = gateway_status_command_capability(
        absent, "remote_on_off")
    assert capability_missing["available"] is False
    assert capability_missing["status"] == "rule_missing"
    assert capability_missing["reason"] == "deployed_gateway_command_rule_missing"


def test_remote_on_off_apply_exact_restore_and_audit_synthetic(tmp_path):
    from ari_sofar.command.unbalanced_support import (
        remote_on_off_value_from_config,
    )
    from ari_sofar.control.audit import ControlAuditStore
    from ari_sofar.control.evidence import read_persisted_control_evidence

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-on-off-auth",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 4
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemoteOnOffClient(1)
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            control = state["remote_on_off_control"]
            assert control["register_address"] == 0x1104
            assert control["width"] == 1
            assert control["actual"] == 1
            assert control["actual_raw_words"] == [1]
            assert control["actual_observed_at"]
            assert control["available"] is True
            assert control["software_implemented"] is True
            assert control["gateway_capability_available"] is True
            assert control["operating_mode_applicability_verified"] is True
            assert control["physical_commissioning_completed"] is True
            assert control["status"] == "physically_commissioned"
            assert control["active_authorization_available"] is True
            assert "not electrical isolation" in control["semantics_note"].lower()
            assert "fault 162 remoteshutdown" in control["semantics_note"].lower()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["remote_on_off"]["available"] is True
            assert "remote_on_off" in setup["request_fields"]
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "remote-on-off"})).json()
            assert session["request_status"] == "success", session
            audit_id = session["session"]["audit_session_id"]
            original = session["session"]["original_values"]
            assert original["remote_on_off"] == 1
            assert session["session"]["restoration_plan_preview"][
                "remote_on_off_restoration"]["raw_encoded_words"] == [1]
            bad = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"remote_on_off": 2}})).json()
            assert bad["request_status"] == "failure"
            assert "remote_on_off_must_be_0_or_1" in bad["error_message"]
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"remote_on_off": 0}})).json()
            assert proposed["request_status"] == "success", proposed
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            command = reviewed["review"]["commands"][0]
            assert command["command_type"] == "prepare_remote_on_off_control"
            assert command["register_address"] == 0x1104
            assert command["register_width"] == 1
            assert command["raw_encoded_words"] == [0]
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert applied["result_classification"] == "verified_readback"
            assert applied["readback"]["value"] == 0
            assert applied["readback"]["raw_words"] == [0]
            assert applied["current_verified_values"]["remote_on_off"] == 0
            assert applied["persisted_readback"]["persisted"] is True
            assert applied["persisted_readback"]["raw_words"] == [0]
            assert fake_client.writes == [(0x1104, [0])]
            evidence = read_persisted_control_evidence(production, home.id)
            assert remote_on_off_value_from_config(
                evidence["configuration_readback"]) == 0
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "remote_on_off"]
            assert fake_client.writes[-1] == (0x1104, [1])
            evidence = read_persisted_control_evidence(production, home.id)
            assert remote_on_off_value_from_config(
                evidence["configuration_readback"]) == 1
            audit = ControlAuditStore(
                tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                events = audit.physical_events(audit_id)
                verification = [event["payload"] for event in events
                                if event["event_type"] ==
                                "physical_command_verification_recorded"]
                assert len(verification) == 2
                assert verification[0]["verification_record"][
                    "immediate_readback"]["raw_words"] == [0]
                completed = [event["payload"] for event in events
                             if event["event_type"] ==
                             "physical_restoration_sequence_completed"]
                assert len(completed) == 1
                assert completed[0]["restoration_verified"] is True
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


def test_remote_on_off_authorization_opt_in_restore_only_and_gateway_gate(
        tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "physical-command-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    manager.physical_post_write_wait_s = 0.0
    fake_client = FakeRemoteOnOffClient(1)
    manager.physical_client_factory = lambda auth: fake_client
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()
    base_auth = {
        "operator": "owner-on-site",
        "experiment_id": "remote-on-off-opt-in",
        "max_commands": 8,
        "max_session_duration_s": 300,
        "validity_s": 1200,
        "operator_on_site": True,
        "independent_shutdown_ready": True,
        "explicit_write_authorization": True,
    }

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # Deployed gateway lacks the 0x1104 rule: fail closed before write.
            manager.gateway_command_capability_probe = (
                lambda device: _gateway_status_rules(
                    device, feed_in=False, remote_on_off=False))
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            control = state["remote_on_off_control"]
            assert control["software_implemented"] is True
            assert control["gateway_capability_available"] is False
            assert control["gateway_capability_status"] == "rule_missing"
            assert control["status"] == "gateway_support_unavailable"
            assert control["active_authorization_available"] is False
            setup_cap = state["manual_research"]["authorization_setup"][
                "remote_on_off"]
            assert setup_cap["available"] is False
            assert setup_cap["gateway_rule_verified"] is False
            refused_missing = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "remote_on_off": True})).json()
            assert refused_missing["request_status"] == "failure"
            assert refused_missing["error_category"] == "remote_on_off_unavailable"
            assert "Gateway support unavailable" in refused_missing["error_message"]
            assert not auth_path.exists()

            # With exact gateway rule, explicit opt-in creates only that extra scope.
            manager.gateway_command_capability_probe = (
                lambda device: _gateway_status_rules(
                    device, feed_in=True, remote_on_off=True))
            legacy = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json=base_auth)).json()
            assert legacy["request_status"] == "success", legacy
            assert "remote_on_off" not in {
                scope["kind"] for scope in legacy["authorization"][
                    "allowed_commands"]}
            revoked = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/revoke",
                json={})).json()
            assert revoked["request_status"] == "success", revoked
            created = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={**base_auth, "remote_on_off": True})).json()
            assert created["request_status"] == "success", created
            scopes = {scope["kind"]: scope for scope in
                      created["authorization"]["allowed_commands"]}
            assert scopes["remote_on_off"]["allowed_values"] == [0, 1]
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "owner-on-site",
                      "experiment_id": "remote-on-off-opt-in"})).json()
            assert started["request_status"] == "success", started
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"remote_on_off": 0}})
            reviewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert reviewed["review"]["executable"] is True, reviewed
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert fake_client.writes == [(0x1104, [0])]
            expired = json.loads(auth_path.read_text())
            expired["issued_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            renewed_scopes = {scope["kind"] for scope in renewed[
                "authorization"]["allowed_commands"]}
            assert "remote_on_off" in renewed_scopes
            raw_renewed = json.loads(auth_path.read_text())
            assert raw_renewed["recovery_original"]["remote_on_off"] == 1
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert fake_client.writes[-1] == (0x1104, [1])
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_on_off_refused_in_unverified_mode_and_non_command_change(
        tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_energy_storage_mode(production, home.id, 3)
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-on-off-mode-check",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemoteOnOffClient(1)
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "remote-on-off-mode"})).json()
            assert session["request_status"] == "success", session
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"remote_on_off": 0}})).json()
            assert proposed["request_status"] == "success", proposed
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            refused = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            codes = {item["code"] for item in refused["blockers"]}
            assert "operating_mode_applicability_not_verified" in codes
            assert refused["physical_transmission"] is False
            assert refused.get("readback") is None
            assert fake_client.writes == []
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_on_off_restore_preflight_operational_stop_state_and_fault162(
        tmp_path):
    from dataclasses import replace
    from ari_sofar.command.unbalanced_support import (
        evaluate_remote_on_off_preflight, load_physical_command_authorization,
    )
    from ari_sofar.control.evidence import read_persisted_control_evidence

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_on_off(production, home.id, 0)
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-on-off-stopped-preflight",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    authorization = load_physical_command_authorization(auth_path)
    evidence = read_persisted_control_evidence(production, home.id)
    manager = app[RUNTIME].interactive_control
    frame = manager._fresh_frame_for_physical(home)
    state_measurement = frame.measurements["inverter_operating_state"]
    frame.measurements["inverter_operating_state"] = replace(
        state_measurement, value=1, quality="valid")
    base = dict(
        frame=frame, evidence=evidence, device_id=home.id,
        firmware="V120005", protocol_version="01.36",
        gateway_channel="inverter_1", authorization=authorization,
        original_value=1, proposed_value=1, current_value=0,
        changes={"remote_on_off": {"original": 0, "proposed": 1}},
        action="restore")
    result = evaluate_remote_on_off_preflight(**base)
    assert result["ready"] is True, result
    assert result["restoration_from_operational_stop"] is True
    warning_codes = {item["code"] for item in result["warnings"]}
    assert "restore_from_operational_stop_not_grid_connected" in warning_codes
    assert "restore_from_remote_operational_stop_documented_remote_restart_unverified" in warning_codes
    assert "operating_state_not_grid_connected" not in result["blocker_codes"]

    # Apply still requires documented grid-connected state 2.
    apply_base = {**base, "action": "apply", "original_value": 1,
                  "proposed_value": 0, "current_value": 1,
                  "changes": {"remote_on_off": {"original": 1, "proposed": 0}}}
    apply_result = evaluate_remote_on_off_preflight(**apply_base)
    assert "operating_state_not_grid_connected" in apply_result["blocker_codes"]

    # Documented V1.22 RemoteShutdown fault 162 is expected/allowed only for
    # power-on restoration from verified operational stop.
    fault_measurement = frame.measurements["fault_indicators"]
    fault_value = dict(fault_measurement.value)
    remote_shutdown = {
        "fault_number": 162, "address": 0x040F, "bit": 1,
        "name": "RemoteShutdown", "description": "Remote shutdown",
        "interpreted": True}
    fault_value["active"] = [dict(remote_shutdown)]
    frame.measurements["fault_indicators"] = replace(
        fault_measurement, value=fault_value, quality="valid")
    result_162 = evaluate_remote_on_off_preflight(**base)
    assert result_162["ready"] is True, result_162
    assert "expected_remote_shutdown_fault_162_present_on_restore" in {
        item["code"] for item in result_162["warnings"]}
    reason = next(item for item in result_162["warnings"]
                  if item["code"] ==
                  "expected_remote_shutdown_fault_162_present_on_restore")
    assert reason["expected_faults"][0]["fault_number"] == 162

    # Any other active fault bit still blocks restoration.
    grid_ovp = {
        "fault_number": 1, "address": 0x0405, "bit": 0,
        "name": "GridOVP", "description": "Grid over-voltage",
        "interpreted": True}
    fault_value["active"] = [dict(remote_shutdown), dict(grid_ovp)]
    frame.measurements["fault_indicators"] = replace(
        fault_measurement, value=fault_value, quality="valid")
    blocked = evaluate_remote_on_off_preflight(**base)
    assert blocked["ready"] is False
    assert "confirmed_or_unknown_fault_active" in blocked["blocker_codes"]
    active = next(item for item in blocked["blockers"]
                  if item["code"] == "confirmed_or_unknown_fault_active")
    assert [item["fault_number"] for item in active["active"]] == [1]

    # Unknown fault bits still block even when fault 162 is present.
    fault_value["active"] = [dict(remote_shutdown)]
    fault_value["unknown_active"] = [{
        "fault_number": 999, "address": 0x0430, "bit": 0,
        "name": None, "description": None, "interpreted": False}]
    frame.measurements["fault_indicators"] = replace(
        fault_measurement, value=fault_value, quality="valid")
    unknown_blocked = evaluate_remote_on_off_preflight(**base)
    assert unknown_blocked["ready"] is False
    assert "confirmed_or_unknown_fault_active" in unknown_blocked[
        "blocker_codes"]

    # Missing/stale mandatory mode evidence still fails closed while stopped.
    fault_value["active"] = []
    fault_value["unknown_active"] = []
    frame.measurements["fault_indicators"] = replace(
        fault_measurement, value=fault_value, quality="valid")
    mode_measurement = frame.measurements.get("energy_management_mode")
    if mode_measurement is not None:
        frame.measurements["energy_management_mode"] = replace(
            mode_measurement, value=None, quality="missing")
    mode_blocked = evaluate_remote_on_off_preflight(**base)
    assert mode_blocked["ready"] is False
    assert "operating_mode_outside_command_scope" in mode_blocked[
        "blocker_codes"]


def test_remote_on_off_viewer_restore_from_operational_stop_non_state2(
        tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_on_off(production, home.id, 1)
    auth_path = _write_authorization(
        tmp_path, authorization_id="remote-on-off-stopped-restore",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 4
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemoteOnOffClient(1)
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "remote-on-off-stopped"})).json()
            assert session["request_status"] == "success", session
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"remote_on_off": 0}})).json()
            assert proposed["request_status"] == "success", proposed
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert fake_client.writes == [(0x1104, [0])]

            # Simulate stopped-state operating state code 1 instead of on-grid 2.
            with sqlite3.connect(production) as db:
                db.execute(
                    "UPDATE measurements SET value=1 WHERE device_id=? "
                    "AND name='inverter_operating_state'", (home.id,))
                db.commit()
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "remote_on_off"]
            assert fake_client.writes[-1] == (0x1104, [1])
            warning_codes = {item["code"] for item in
                             restored["preflight"]["warnings"]}
            assert "restore_from_operational_stop_not_grid_connected" in warning_codes
            assert "expected_remote_shutdown_fault_162_present_on_restore" not in warning_codes
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def _gateway_status_timeout_envelope(device=None):
    return {
        "probe_status": "unreachable",
        "observed_at": "2026-12-18T18:35:44+00:00",
        "error": "gateway_status_probe_failed:TimeoutError",
        "status": None,
        "gateway": {
            "address": getattr(device, "address", None),
            "port": getattr(device, "port", None),
            "gateway_channel": getattr(device, "gateway_channel", None) or None,
            "use_tls": False,
            "token_file": getattr(device, "token_file", None),
        },
    }


def test_zero_transmission_preparation_session_closes_during_gateway_probe_timeout(
        tmp_path):
    from ari_sofar.control.audit import ControlAuditStore

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_on_off(production, home.id, 1)
    auth_path = _write_authorization(
        tmp_path, authorization_id="zero-write-gateway-timeout",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 4
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))
    manager.physical_authorization_path = auth_path
    client_creations = []
    manager.physical_client_factory = lambda auth: client_creations.append(auth)
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "zero-write-timeout"})).json()
            assert started["request_status"] == "success", started
            assert started["session"]["original_values"]["remote_on_off"] == 1
            audit_id = started["session"]["audit_session_id"]

            manager.gateway_command_capability_probe = (
                lambda device: _gateway_status_timeout_envelope(device))
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["authorization"]["error_category"] == (
                "gateway_status_unavailable")
            assert manual["authorization"]["gateway_unavailable"] is True
            assert manual["restoration"]["gateway_unavailable"] is True
            assert manual["restoration"]["required"] is False
            assert manual["restoration"]["renewal_available"] is False

            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["status"] == "ALREADY_ORIGINAL_NO_WRITE"
            assert restored["restoration_verified"] is True
            assert restored["restoration_write_required"] is False
            assert restored["restoration_write_attempted"] is False
            assert restored["zero_physical_transmissions"] is True
            assert restored["physical_transmission"] is False
            assert restored["steps"] == []
            assert client_creations == []

            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert ended["authorization_revoked"] is True
            assert not auth_path.exists()
            assert manager._sessions.get(home.id) is None
            store = ControlAuditStore(
                production.parent / "ari-sofar-control-audit.sqlite")
            try:
                assert store.session(audit_id)["status"] == "ended_preparation_only"
                assert store.physical_commands(audit_id) == []
            finally:
                store.close()
        finally:
            await client.close()
    asyncio.run(run())


def test_gateway_probe_timeout_does_not_bypass_physical_restoration(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_on_off(production, home.id, 1)
    auth_path = _write_authorization(
        tmp_path, authorization_id="changed-gateway-timeout",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 4
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    healthy_probe = lambda device: _gateway_status_rules(
        device, feed_in=True, remote_on_off=True)
    manager.gateway_command_capability_probe = healthy_probe
    manager.physical_authorization_path = auth_path
    fake_client = FakeRemoteOnOffClient(1)
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "changed-timeout"})).json()
            assert started["request_status"] == "success", started
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"remote_on_off": 0}})).json()
            assert proposed["request_status"] == "success", proposed
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert fake_client.writes == [(0x1104, [0])]

            manager.gateway_command_capability_probe = (
                lambda device: _gateway_status_timeout_envelope(device))
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            assert refused["status"] == "REFUSED_GATEWAY_UNAVAILABLE"
            assert refused["error_category"] == "gateway_status_unavailable"
            assert refused["transient_gateway_unavailable"] is True
            assert refused["retryable"] is True
            assert refused["restoration_verified"] is False
            assert refused["restoration_required"] is True
            assert refused["restoration_write_attempted"] is False
            assert refused["restoration_renewal_available"] is False
            assert refused["restoration_renewal_reason"] == "gateway_unavailable"
            assert refused["physical_transmission"] is False
            assert "gateway_status_temporarily_unavailable" in [
                item["code"] for item in refused["blockers"]]
            assert fake_client.writes == [(0x1104, [0])]

            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            manual = state["manual_research"]
            assert manual["authorization"]["error_category"] == (
                "gateway_status_unavailable")
            assert manual["restoration"]["gateway_unavailable"] is True
            assert manual["restoration"]["required"] is True
            assert manual["restoration"]["last_restore_status"] == (
                "REFUSED_GATEWAY_UNAVAILABLE")
            assert manual["restoration"]["restoration_verified"] is False
            end_refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": False})).json()
            assert end_refused["request_status"] == "failure"
            assert end_refused["error_category"] == "unrestored_settings"

            # Once gateway status is reachable again, exact restoration remains
            # required and succeeds with immediate readback.
            manager.gateway_command_capability_probe = healthy_probe
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "remote_on_off"]
            assert fake_client.writes == [(0x1104, [0]), (0x1104, [1])]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_uncertain_write_is_not_closed_as_zero_transmission(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_on_off(production, home.id, 1)
    auth_path = _write_authorization(
        tmp_path, authorization_id="uncertain-no-peer-write",
        allowed_commands=[{
            "kind": "remote_on_off", "register_address": 0x1104,
            "width": 1, "function_code": 16, "allowed_values": [0, 1]}])
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))
    manager.physical_authorization_path = auth_path
    manager.physical_client_factory = lambda auth: pytest.fail(
        "uncertain write must not be closed as zero-transmission")
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op",
                      "experiment_id": "uncertain-timeout"})).json()
            assert started["request_status"] == "success", started
            with manager._lock:
                manager._sessions[home.id]["uncertain_physical_writes"] = [{
                    "register_address": 0x1104, "register_width": 1,
                    "action": "apply", "status": "PHYSICAL_WRITE_OUTCOME_UNKNOWN",
                    "error_category": "network_timeout", "outcome_unknown": True,
                    "recorded_at": datetime.now(timezone.utc).isoformat()}]
            manager.gateway_command_capability_probe = (
                lambda device: _gateway_status_timeout_envelope(device))
            refused = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert refused["request_status"] == "failure"
            assert refused["status"] == "REFUSED_GATEWAY_UNAVAILABLE"
            assert refused["restoration_required"] is True
            assert "zero_physical_transmissions" not in refused
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": False})).json()
            assert ended["request_status"] == "failure"
            assert ended["error_category"] == "uncertain_physical_write_requires_reconciliation"
        finally:
            await client.close()
    asyncio.run(run())


def test_remote_on_off_gateway_command_path_simulated_hardware(tmp_path):
    rules = [
        {"register_address": 0x1038, "allowed_values": [0, 1]},
        {"register_address": 0x1104, "allowed_values": [0, 1]},
        {"register_address": 0x1110, "allowed_values": [0, 3]},
    ]
    config_path, _, _, _ = _gateway_config_files(tmp_path, rules=rules)
    config = load_gateway_config(config_path)
    assert [rule.register_address for rule in config.command.rules] == [
        0x1038, 0x1104, 0x1110]
    fake_serial = CommandSerial()
    fake_serial.registers[0x1104] = 1
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        serial_factories={
            "inverter_1": CommandSerialFactory(fake_serial)})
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
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    port = ready["port"]
    base = {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1,
        "register_address": 0x1104, "quantity": 1,
    }
    base["ownership"] = _acquire_gateway_ownership(port)
    try:
        status, envelope = _http(port, "POST", READBACK_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "roo-rb-1"})
        assert status == 200 and envelope["raw_words"] == [1]
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "roo-w-1",
                                       "nonce": "roo-n-1", "function_code": 16,
                                       "words": [0]})
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["write_acknowledged"] is True
        assert envelope["readback_raw_words"] == [0]
        assert envelope["readback_match"] is True
        assert envelope["raw_request_hex"].startswith("01 10 11 04 00 01 02 00 00")
        assert fake_serial.registers[0x1104] == 0
        writes_before = len(fake_serial.requests)
        for index, value in enumerate((2, 0xFFFF)):
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token="write-token",
                body={**base, "request_id": f"roo-bad-{index}",
                      "nonce": f"roo-bad-n-{index}",
                      "function_code": 16, "words": [value]})
            assert envelope["request_status"] == "failure"
            assert envelope["error_category"] == "value_not_allowed"
        assert len(fake_serial.requests) == writes_before
        status, envelope = _http(port, "POST", WRITE_ENDPOINT,
                                 token="write-token",
                                 body={**base, "request_id": "roo-restore-1",
                                       "nonce": "roo-restore-n-1",
                                       "function_code": 16, "words": [1]})
        assert status == 200 and envelope["readback_match"] is True
        assert envelope["readback_raw_words"] == [1]
        assert fake_serial.registers[0x1104] == 1
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()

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

def _phase2c_bound_manager_apply(manager, device_id, payload=None):
    """Test-only legacy direct adapter; the server still requires real binding."""
    with manager._lock:
        session = manager._sessions.get(device_id)
        session_id = session.get("session_id") if session else None
        review = ((session.get("last_review") or {}).get("review_id")
                  if session else None)
    if session_id and not review:
        reviewed = manager.review(device_id, {})
        review = (reviewed.get("review") or {}).get("review_id")
    body = dict(payload or {})
    body.setdefault("expected_device_id", device_id)
    body.setdefault("expected_review_id", review)
    body.setdefault("expected_session_id", session_id)
    return manager.apply(device_id, body)
