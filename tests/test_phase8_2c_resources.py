"""Phase 8.2C NET-05/RES-02 resource and tunnel configuration tests.

Offline/synthetic only: temporary units, fake serial fixtures and loopback
synthetic gateway fixtures. No production config, database, service, serial
port, inverter or gateway is touched.
"""
from __future__ import annotations

import logging
from pathlib import Path
import shlex
import threading
import time
import uuid

import pytest

from ari_sofar.lifecycle import Lifecycle
import ari_sofar.transport.modbus_rtu as modbus_rtu_module
from ari_sofar.transport.modbus_rtu import ModbusRtuTransport, reset_channel_timing_for_tests

from test_modbus_rtu import FakeSerial, FakeSerialFactory, frame
from test_remote_rtu import (
    GatewaySerial, SerialFactory, _channel, _http_request, running_gateway,
)

ROOT = Path(__file__).parents[1]


def _ssh_options(exec_start: str) -> dict[str, str]:
    tokens = shlex.split(exec_start)
    assert tokens[0] == "/usr/bin/ssh"
    options: dict[str, str] = {}
    for index, token in enumerate(tokens):
        if token == "-o" and index + 1 < len(tokens):
            key, _, value = tokens[index + 1].partition("=")
            options[key] = value
        elif token.startswith("-o") and "=" in token[2:]:
            key, _, value = token[2:].partition("=")
            options[key] = value
    return options


def _tunnel_expected_options(unit_text: str) -> dict[str, object]:
    exec_line = next(line for line in unit_text.splitlines()
                     if line.startswith("ExecStart="))
    exec_start = exec_line.split("=", 1)[1]
    tokens = shlex.split(exec_start)
    options = _ssh_options(exec_start)
    restarte_sec = 0
    for line in unit_text.splitlines():
        if line.startswith("RestartSec="):
            restarte_sec = int(line.split("=", 1)[1])
    interval = float(options["ServerAliveInterval"])
    count = int(options["ServerAliveCountMax"])
    connect = float(options["ConnectTimeout"])
    detection_reconnect_bound = interval * count + connect + restarte_sec
    return {
        "tokens": tokens, "options": options,
        "detection_reconnect_bound_s": detection_reconnect_bound,
    }


def test_net05_lifecycle_tunnel_unit_bounds_blackhole_and_preserves_hardening(
        tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    systemd_dir = tmp_path / "systemd-user"
    monkeypatch.setenv("HOME", str(home))
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "ARI_SOFAR_SYSTEMD_DIR": str(systemd_dir),
        "ARI_SOFAR_DISABLE_SYSTEMD": "1",
    }
    lifecycle = Lifecycle(tmp_path / "work", state_dir=tmp_path / "state",
                          env=env)
    result = lifecycle.ensure_tunnel_unit(
        "ari-sofar-snapshot-tunnel.service", ssh_host="omarchy.invalid",
        ssh_user="operator", local_port=18082, remote_port=18082)
    unit_text = Path(result["path"]).read_text(encoding="utf-8")
    parsed = _tunnel_expected_options(unit_text)
    options = parsed["options"]
    assert options["StrictHostKeyChecking"] == "yes"
    assert options["ExitOnForwardFailure"] == "yes"
    assert options["TCPKeepAlive"] == "yes"
    assert options["BatchMode"] == "yes"
    assert options["ServerAliveInterval"] == "10"
    assert options["ServerAliveCountMax"] == "2"
    assert options["ConnectTimeout"] == "10"
    assert parsed["detection_reconnect_bound_s"] <= 45.0
    tokens = parsed["tokens"]
    forward_index = tokens.index("-L")
    assert tokens[forward_index + 1] == "127.0.0.1:18082:127.0.0.1:18082"
    assert "operator@omarchy.invalid" in tokens
    # Unit safety/restart policy preserved.
    assert "Restart=always" in unit_text
    assert "StartLimitIntervalSec=0" in unit_text


def test_net05_example_tunnel_unit_matches_hardened_options():
    example = (ROOT / "docs" / "ari-sofar-snapshot-tunnel.service.example").read_text(
        encoding="utf-8")
    parsed = _tunnel_expected_options(example)
    options = parsed["options"]
    assert options["StrictHostKeyChecking"] == "yes"
    assert options["ExitOnForwardFailure"] == "yes"
    assert options["TCPKeepAlive"] == "yes"
    assert options["BatchMode"] == "yes"
    assert options["ServerAliveInterval"] == "10"
    assert options["ServerAliveCountMax"] == "2"
    assert options["ConnectTimeout"] == "10"
    assert parsed["detection_reconnect_bound_s"] <= 45.0
    tokens = parsed["tokens"]
    assert tokens[tokens.index("-L") + 1] == "127.0.0.1:18082:127.0.0.1:18082"
    assert "REPLACE_USER@OMARCHY_HOST" in tokens


def test_res02_modbus_rtu_flat_thread_count_over_1000_transactions(
        monkeypatch):
    reset_channel_timing_for_tests()
    fake = FakeSerial()
    fake.queue(*[frame([index & 0xFFFF]) for index in range(1001)])
    path = f"/dev/fake-rtu-thread-stress-{uuid.uuid4().hex}"
    transport = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(fake),
        serial_timeout_s=0.05)
    real_start = threading.Thread.start
    started: list[str] = []

    def counting_start(self):
        started.append(self.name)
        return real_start(self)

    try:
        # Warm up lazily creates the fixed per-transport worker thread(s).
        transport.read_holding_registers(0x0404, 1)
        baseline_threads = {thread.ident for thread in threading.enumerate()}
        monkeypatch.setattr(threading.Thread, "start", counting_start)
        peak_extra = 0
        for index in range(1000):
            # Skip only the 20 ms inter-request spacing in this stress fixture;
            # dedicated timing tests cover the gap invariant itself.
            runtime = transport._runtime
            with modbus_rtu_module._runtime_guard:
                runtime.last_completion = None
                runtime.last_failure = None
            assert transport.read_holding_registers(0x0404, 1) == [(index + 1) & 0xFFFF]
            current = threading.enumerate()
            extra = sum(1 for thread in current
                        if thread.ident not in baseline_threads)
            peak_extra = max(peak_extra, extra)
        # No thread was started per transaction/read/write/flush.
        assert started == []
        assert peak_extra == 0
        assert transport.diagnostics()["successful_transactions"] == 1001
        # Closing/disconnecting also reuses a single fixed persistent worker
        # rather than creating a thread per close operation.
        transport.disconnect()
        assert len(started) <= 2
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if not any(thread.is_alive() and
                       thread.name.startswith("modbus-rtu-")
                       for thread in threading.enumerate()):
                break
            time.sleep(0.01)
        assert not any(thread.is_alive() and
                       thread.name.startswith("modbus-rtu-")
                       for thread in threading.enumerate())
    finally:
        monkeypatch.undo()
        transport.disconnect()
        reset_channel_timing_for_tests()
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if not any(thread.is_alive() and thread.name.startswith("modbus-rtu-")
                   for thread in threading.enumerate()):
            break
        time.sleep(0.01)
    assert not any(thread.is_alive() and thread.name.startswith("modbus-rtu-")
                   for thread in threading.enumerate())


def test_res02_gateway_steady_state_success_debug_and_failures_warn(
        tmp_path, caplog):
    serial = GatewaySerial()
    factory = SerialFactory(serial)
    channel = _channel(path=f"/dev/fake-gw-phase8-2c-{tmp_path.name}")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory}) as gateway:
        caplog.clear()
        caplog.set_level(logging.DEBUG, logger="ari_sofar.gateway")
        statuses = []
        for index in range(5):
            status, envelope, _ = _http_request(
                gateway["port"], "POST",
                "/v1/read-holding-registers",
                body={"protocol": "ari-rtu-gateway/1",
                      "request_id": f"steady-{index}",
                      "channel": "inverter_1", "slave_id": 1,
                      "register_address": 0x0404, "quantity": 4},
                token=gateway["token"])
            statuses.append((status, envelope.get("request_status")))
        assert statuses == [(200, "success")] * 5
        done_records = [record for record in caplog.records
                        if "event=gateway_request_done" in record.getMessage()]
        assert len(done_records) == 5
        assert all(record.levelno == logging.DEBUG for record in done_records)
        assert not [record for record in caplog.records
                    if record.levelno >= logging.INFO
                    and "event=gateway_request_done" in record.getMessage()]

        # A protocol/authentication failure remains visible at WARNING.
        caplog.clear()
        status, envelope, _ = _http_request(
            gateway["port"], "POST", "/v1/read-holding-registers",
            body={"protocol": "ari-rtu-gateway/1", "request_id": "bad-auth",
                  "channel": "inverter_1", "slave_id": 1,
                  "register_address": 0x0404, "quantity": 4},
            token="wrong-token")
        assert status == 401
        warnings = [record for record in caplog.records
                    if record.levelno == logging.WARNING]
        assert any("event=gateway_auth_failure" in record.getMessage()
                   for record in warnings)

        # A serial/protocol failure request is logged at WARNING, not INFO.
        serial.mode = "malformed"
        caplog.clear()
        status, envelope, _ = _http_request(
            gateway["port"], "POST", "/v1/read-holding-registers",
            body={"protocol": "ari-rtu-gateway/1",
                  "request_id": "malformed-1",
                  "channel": "inverter_1", "slave_id": 1,
                  "register_address": 0x0404, "quantity": 4},
            token=gateway["token"])
        assert envelope.get("request_status") == "failure"
        warning_done = [record for record in caplog.records
                        if record.levelno == logging.WARNING
                        and "event=gateway_request_done" in record.getMessage()]
        assert warning_done
        assert not [record for record in caplog.records
                    if record.levelno == logging.INFO
                    and "event=gateway_request_done" in record.getMessage()]
