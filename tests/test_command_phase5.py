"""Phase 5 isolated restricted-command transport and virtual-serial bench tests.

All tests are synthetic/PTY-only.  They never open a real serial port, never
contact a production gateway/inverter and always assert physical_transmission
is false.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import json
import math
import os
from pathlib import Path
import select
import threading
import time
import uuid

from aiohttp import web
import pytest

from ari_sofar.command.bench_slave import ModbusRtuSlaveEmulator, VirtualSerialBench
from ari_sofar.command.client import CommandGatewayClient, CommandGatewayClientError
from ari_sofar.command.config import (CommandBenchConfig, CommandGatewayConfig,
                                      CommandGatewayServerConfig,
                                      load_command_gateway_config)
from ari_sofar.command.gateway import (CommandGatewayRuntime,
                                       create_command_gateway_app)
from ari_sofar.command.isolation import (BenchIsolationError,
                                         validate_bench_isolation)
from ari_sofar.command.policy import (BenchCommandPolicy, BenchPolicyError,
                                      EXECUTION_ENVIRONMENT,
                                      REVIEWED_BENCH_GROUPS)
from ari_sofar.command.session import (BENCH_CAPABILITY_EVIDENCE,
                                       BenchControlSession,
                                       bench_authorization,
                                       build_synthetic_bench_frame)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.commands import (prepare_command_plan,
                                        prepare_combined_passive_plan)
from ari_sofar.control.gateway_auth import WriteAuthorizationGrant
from ari_sofar.control.models import (CommandType, OperatorAuthorization)
from ari_sofar.control.ownership import (BENCH_CONTROL, READ_ONLY_MONITORING,
                                         ControlOwnershipRegistry)
from ari_sofar.control.rate_limit import WriteRateLimiter, WriteRatePolicy
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.control.state_machine import ControlSessionStateMachine
from ari_sofar.control.watchdog import SimulatedWatchdog
from ari_sofar.gateway.protocol import (PROTOCOL_VERSION as READ_PROTOCOL,
                                        READ_ENDPOINT, STATUS_ENDPOINT)
from ari_sofar.transport.errors import (
    TransportConfigurationError, TransportError, TransportGatewayBusyError,
    TransportModbusExceptionError, TransportProtocolError,
    TransportTimeoutError,
)
from ari_sofar.transport.modbus_rtu import (
    FUNCTION_READ_HOLDING_REGISTERS, FUNCTION_WRITE_MULTIPLE_REGISTERS,
    FUNCTION_WRITE_SINGLE_REGISTER, ModbusRtuTransport, build_fc03_request,
    build_fc06_request, build_fc16_request, crc16_modbus,
    parse_fc06_response, parse_fc16_response,
)

from test_remote_rtu import (_http_request, _make_token, _channel,
                             running_gateway)


def _http(port, method, path, *, body=None, token=None, headers=None,
          timeout=5.0):
    return _http_request(port, method, path, body=body, token=token,
                         headers=headers, timeout=timeout)


def _plan(device_id="bench_inverter", firmware="BENCH-V120005"):
    return prepare_command_plan(
        CommandType.PREPARE_COMBINED_PASSIVE_TARGET, device_id=device_id,
        firmware=firmware, transport="virtual_serial_bench",
        gdes_w=0, blo_w=100, bup_w=100)


def _mode_plan(mode=3, device_id="bench_inverter",
               firmware="BENCH-V120005", function_code=None):
    plan = prepare_command_plan(
        CommandType.PREPARE_OPERATING_MODE_TRANSITION, device_id=device_id,
        firmware=firmware, transport="virtual_serial_bench", mode=mode)
    if function_code is not None:
        plan.function_code = function_code
    return plan


def make_grant(session_id="bench-session-1", *, device_id="bench_inverter",
               slave_id=1, function_codes=(16,),
               register_ranges=((0x1110, 1), (0x1184, 2), (0x1187, 6),
                                (0x1189, 4)),
               value_ranges=None, issued_at=None, expires_at=None,
               max_commands=50, max_rate_per_minute=100, revoked=False):
    now = datetime.now(timezone.utc)
    if value_ranges is None:
        value_ranges = {
            "gdes_w": (-500, 500), "blo_w": (-500, 500), "bup_w": (-500, 500),
            "timeout_s": (0, 65535), "timeout_action": (0, 1),
            "energy_storage_mode": (0, 3),
        }
    return WriteAuthorizationGrant(
        grant_id=f"grant-{uuid.uuid4().hex}", device_id=device_id,
        slave_id=slave_id, session_id=session_id,
        function_codes=tuple(function_codes),
        register_ranges=tuple(register_ranges),
        value_ranges=dict(value_ranges),
        issued_at=issued_at or (now - timedelta(minutes=10)).isoformat(),
        expires_at=expires_at or (now + timedelta(minutes=30)).isoformat(),
        max_commands=max_commands, max_rate_per_minute=max_rate_per_minute,
        operator="bench-op", experiment_id="bench-exp", revoked=revoked)


def make_config(bench, tmp_path, *, policy=None, grants=(),
                token_file=None, **server_overrides):
    policy = policy or BenchCommandPolicy()
    token_file = token_file or tmp_path / "command-token"
    if not Path(token_file).exists():
        Path(token_file).write_text("bench-command-secret")
        Path(token_file).chmod(0o600)
    server_kwargs = dict(
        bind_address="127.0.0.1", port=0,
        protocol_version="ari-rtu-command-gateway/1",
        command_token_file=str(token_file),
        allowed_clients=("127.0.0.1/32", "::1/128"),
        max_request_bytes=8192, max_concurrent_requests=4,
        rate_limit_per_second=200.0, rate_limit_burst=400,
        request_timeout_s=5.0, duplicate_cache_ttl_s=60.0,
        duplicate_cache_max_entries=256)
    server_kwargs.update(server_overrides)
    server = CommandGatewayServerConfig(**server_kwargs)
    bench_config = CommandBenchConfig(
        serial_path=bench.slave_path, slave_id=bench.slave.slave_id,
        environment=EXECUTION_ENVIRONMENT,
        serial_baud=9600, serial_bytesize=8, serial_parity="N",
        serial_stopbits=1, serial_timeout_s=0.4,
        serial_min_gap_ms=20.0, recovery_window_s=0.1,
        isolation=bench.isolation_evidence)
    return CommandGatewayConfig(
        server=server, bench=bench_config, policy=policy,
        grants=tuple(grants))


@contextmanager
def running_command_gateway(tmp_path, bench, *, policy=None, grants=(),
                            token="bench-command-secret", serial_factory=None,
                            audit_store=None, ownership_registry=None,
                            monitor_owns_channel=False, clock=None,
                            wall_clock=None, server_overrides=None):
    config = make_config(
        bench, tmp_path, policy=policy, grants=grants,
        **(server_overrides or {}))
    app = create_command_gateway_app(
        config, token=token, serial_factory=serial_factory,
        audit_store=audit_store, ownership_registry=ownership_registry,
        monitor_owns_channel=monitor_owns_channel,
        clock=clock or time.monotonic, wall_clock=wall_clock)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    result = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            result.update(
                runner=runner,
                port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    try:
        yield {"port": result["port"], "config": config,
               "token": token, "app": app}
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()


# ---- Modbus RTU framing and guarded write transport -----------------------

def test_fc16_and_fc06_frame_builders_parsers_and_rejections():
    request = build_fc16_request(0x1187, [0, 1, 0, 100, 0, 100], slave_id=1)
    assert request[:7] == bytes.fromhex("01 10 11 87 00 06 0C")
    assert int.from_bytes(request[-2:], "little") == crc16_modbus(request[:-2])
    echo = request[:6] + crc16_modbus(request[:6]).to_bytes(2, "little")
    parsed = parse_fc16_response(
        echo, slave_id=1, register_addr=0x1187, quantity=6)
    assert parsed["quantity"] == 6 and parsed["raw_hex"] == echo.hex(" ").upper()
    with pytest.raises(TransportProtocolError):
        parse_fc16_response(echo[:-1] + bytes((echo[-1] ^ 0xFF,)),
                            slave_id=1, register_addr=0x1187, quantity=6)
    wrong_echo = echo[:2] + bytes.fromhex("11 88") + echo[4:]
    wrong_echo = wrong_echo[:-2] + crc16_modbus(wrong_echo[:-2]).to_bytes(2, "little")
    with pytest.raises(Exception):
        parse_fc16_response(wrong_echo, slave_id=1, register_addr=0x1187,
                            quantity=6)
    exception_body = bytes((1, 0x90, 2))
    exception = exception_body + crc16_modbus(exception_body).to_bytes(2, "little")
    with pytest.raises(TransportModbusExceptionError) as exc_info:
        parse_fc16_response(exception, slave_id=1, register_addr=0x1187,
                            quantity=6)
    assert exc_info.value.exception_code == 2

    fc06 = build_fc06_request(0x1110, 3, slave_id=7)
    assert fc06[:6] == bytes.fromhex("07 06 11 10 00 03")
    assert int.from_bytes(fc06[-2:], "little") == crc16_modbus(fc06[:-2])
    assert parse_fc06_response(
        fc06, slave_id=7, register_addr=0x1110, value=3)["value"] == 3
    bad_fc06 = fc06[:-1] + bytes((fc06[-1] ^ 0x01,))
    with pytest.raises(TransportProtocolError):
        parse_fc06_response(bad_fc06, slave_id=7, register_addr=0x1110, value=3)

    for args in ((0x1187, [1] * 6, 0), (0x1187, [1] * 6, 248),
                 (0x1187, [1] * 124, 1), (0x1187, [1] * 123, 0xFFFF)):
        with pytest.raises(TransportConfigurationError):
            build_fc16_request(*args)
    with pytest.raises(TransportConfigurationError):
        build_fc16_request(0x1187, [0x10000], 1)
    with pytest.raises(TransportConfigurationError):
        build_fc06_request(0x1110, 3, slave_id=0)


def test_modbus_rtu_transport_writes_are_disabled_by_default_and_allowlisted():
    def new_transport(**kwargs):
        return ModbusRtuTransport(
            f"/dev/fake-{uuid.uuid4().hex}", open_now=False,
            serial_factory=lambda *a: None, **kwargs)

    with pytest.raises(TransportConfigurationError):
        new_transport(allow_writes=True, write_allowlist=())
    with pytest.raises(TransportConfigurationError):
        new_transport(allow_writes=False, write_allowlist=((0x1187, 6),))
    fc06_transport = new_transport(
        allow_writes=True, allow_fc06=True,
        write_allowlist=((0x1110, 1),))
    try:
        assert fc06_transport.allow_fc06 is True
        assert fc06_transport.write_allowlist == frozenset({(0x1110, 1)})
    finally:
        fc06_transport.disconnect()
    transport = new_transport(
        allow_writes=True, write_allowlist=((0x1187, 6),))
    try:
        with pytest.raises(TransportConfigurationError):
            transport.write_multiple_registers(0x1184, [1, 0])
        with pytest.raises(TransportConfigurationError):
            transport.write_single_register(0x1187, 1)
    finally:
        transport.disconnect()
    read_only = new_transport()
    try:
        with pytest.raises(TransportConfigurationError):
            read_only.write_multiple_registers(0x1187, [1] * 6)
        with pytest.raises(TransportConfigurationError):
            read_only.write_single_register(0x1110, 3)
        diag = read_only.diagnostics()
        assert diag["allow_writes"] is False
        assert diag["write_transactions"] == 0
    finally:
        read_only.disconnect()

def test_fc16_and_fc06_over_pty_are_byte_exact_and_protocol_errors_handled():
    with VirtualSerialBench(allow_fc06=True) as bench:
        transport = ModbusRtuTransport(
            bench.slave_path, slave_id=1, serial_timeout_s=0.3,
            allow_writes=True, write_allowlist=((0x1110, 1), (0x1187, 6)),
            allow_fc06=True)
        try:
            result = transport.write_multiple_registers(
                0x1187, [0, 1, 0, 100, 0, 100])
            assert result["quantity"] == 6
            request = bytes.fromhex(result["raw_request_hex"].replace(" ", ""))
            response = bytes.fromhex(result["raw_response_hex"].replace(" ", ""))
            assert request[:7] == bytes.fromhex("01 10 11 87 00 06 0C")
            assert int.from_bytes(request[-2:], "little") == crc16_modbus(
                request[:-2])
            assert response == request[:6] + crc16_modbus(
                request[:6]).to_bytes(2, "little")
            assert transport.read_holding_registers(0x1187, 6) == [
                0, 1, 0, 100, 0, 100]
            fc06 = transport.write_single_register(0x1110, 3)
            assert fc06["value"] == 3
            assert bytes.fromhex(fc06["raw_request_hex"].replace(" ", ""))[
                1] == 0x06
            assert bench.bank.get_u16(0x1110) == 3
            diag = transport.diagnostics()
            assert diag["successful_writes"] == 2
            assert diag["last_write_request_hex"]
            assert diag["last_write_response_hex"]
            assert diag["last_write_latency_ms"] is not None
            # Unknown/partial targets are rejected before touching the PTY.
            before = len(bench.slave.requests)
            with pytest.raises(TransportConfigurationError):
                transport.write_multiple_registers(0x1184, [1, 0])
            with pytest.raises(TransportConfigurationError):
                transport.write_multiple_registers(0x1187, [1] * 2)
            with pytest.raises(TransportConfigurationError):
                transport.write_single_register(0x1184, 1)
            assert len(bench.slave.requests) == before
        finally:
            transport.disconnect()


# ---- Policy and isolation --------------------------------------------------

def test_bench_policy_exact_allowlist_rejects_arbitrary_partial_and_production():
    policy = BenchCommandPolicy()
    assert set(REVIEWED_BENCH_GROUPS) == {
        "combined_passive_target", "battery_bounds", "timeout_fallback",
        "energy_storage_mode"}
    assert REVIEWED_BENCH_GROUPS["combined_passive_target"].range_key == (0x1187, 6)
    assert REVIEWED_BENCH_GROUPS["battery_bounds"].range_key == (0x1189, 4)
    assert REVIEWED_BENCH_GROUPS["timeout_fallback"].range_key == (0x1184, 2)
    assert REVIEWED_BENCH_GROUPS["energy_storage_mode"].range_key == (0x1110, 1)

    plans = [
        _plan(),
        prepare_command_plan(
            CommandType.PREPARE_COMBINED_BATTERY_BOUNDS,
            device_id="bench_inverter", firmware="BENCH-V120005",
            transport="virtual_serial_bench", blo_w=100, bup_w=200),
        prepare_command_plan(
            CommandType.PREPARE_WATCHDOG_CONFIGURATION,
            device_id="bench_inverter", firmware="BENCH-V120005",
            transport="virtual_serial_bench", timeout_s=300, timeout_action=0),
        _mode_plan(),
    ]
    assert [policy.validate_command(plan.to_dict(), slave_id=1).name
            for plan in plans] == [
        "combined_passive_target", "battery_bounds", "timeout_fallback",
        "energy_storage_mode"]
    # Readback allowlist is also exact.
    assert policy.validate_readback(
        address=0x1187, width=6, device_id="bench_inverter",
        firmware="BENCH-V120005", slave_id=1).name == "combined_passive_target"
    with pytest.raises(BenchPolicyError):
        policy.validate_readback(
            address=0x1104, width=1, device_id="bench_inverter",
            firmware="BENCH-V120005", slave_id=1)
    with pytest.raises(BenchPolicyError):
        policy.validate_readback(
            address=0x1187, width=2, device_id="bench_inverter",
            firmware="BENCH-V120005", slave_id=1)

    read_plan = prepare_command_plan(
        CommandType.READ_CURRENT_CONTROL_CONFIGURATION,
        device_id="bench_inverter", firmware="BENCH-V120005",
        transport="virtual_serial_bench")
    arbitrary = _plan().to_dict()
    arbitrary["register_address"] = 0x1104
    arbitrary["register_width"] = 1
    partial = _plan().to_dict()
    partial["register_width"] = 2
    wrong_words = _mode_plan().to_dict()
    wrong_words["raw_encoded_words"] = [0]
    mode4 = _mode_plan().to_dict()
    mode4["proposed_value"] = {"energy_storage_mode": 4}
    mode4["raw_encoded_words"] = [4]
    bad_fc06 = _plan().to_dict()
    bad_fc06["function_code"] = 6
    for bad in (read_plan.to_dict(), arbitrary, partial, wrong_words, mode4,
                bad_fc06):
        with pytest.raises(BenchPolicyError):
            policy.validate_command(bad, slave_id=1)
    for device_id, firmware, slave_id in (
            ("inverter_home", "BENCH-V120005", 1),
            ("inverter_lab", "BENCH-V120005", 1),
            ("bench_inverter", "V120005", 1),
            ("bench_inverter", "BENCH-V120005", 0),
            ("bench_inverter", "BENCH-V120005", 2)):
        with pytest.raises(BenchPolicyError):
            policy.validate_identity(
                device_id=device_id, firmware=firmware, slave_id=slave_id)
    with pytest.raises(BenchPolicyError):
        BenchCommandPolicy(device_id="inverter_home")
    with pytest.raises(BenchPolicyError):
        BenchCommandPolicy(device_id="inverter_lab")
    with pytest.raises(BenchPolicyError):
        BenchCommandPolicy(execution_classification="isolated_hardware_bench")
    with pytest.raises(BenchPolicyError):
        BenchCommandPolicy(execution_classification="physical_inverter")
    with pytest.raises(BenchPolicyError):
        BenchCommandPolicy(require_virtual_serial_bench=False)
    # FC06 only with explicit opt-in and only for the single mode register.
    fc06_policy = BenchCommandPolicy(allow_fc06=True)
    fc06_mode = _mode_plan(function_code=6).to_dict()
    assert fc06_policy.validate_command(fc06_mode, slave_id=1).name == (
        "energy_storage_mode")
    fc06_other = _mode_plan(function_code=6).to_dict()
    fc06_other["register_address"] = 0x1187
    fc06_other["register_width"] = 6
    with pytest.raises(BenchPolicyError):
        fc06_policy.validate_command(fc06_other, slave_id=1)
    with pytest.raises(BenchPolicyError):
        fc06_policy.validate_command(fc06_mode, slave_id=1,
                                     execution_environment="physical_inverter")


def test_rate_policy_defaults_and_duplicate_suppression_are_preserved():
    policy = WriteRatePolicy()
    assert policy.min_command_interval_s == 5.0
    assert policy.max_commands_per_minute == 6
    assert policy.max_session_commands == 50
    assert policy.target_change_threshold_w == 10.0
    assert policy.duplicate_suppression_window_s == 30.0
    assert policy.endurance_resolved is False
    assert policy.allow_high_frequency is False
    plan = _plan()
    high_freq = WriteRateLimiter(WriteRatePolicy(
        min_command_interval_s=0.5, allow_high_frequency=False))
    decision = high_freq.evaluate(plan, now=1.0, session_id="s", record=False)
    assert decision["allowed"] is False
    assert "unresolved_endurance_forbids_high_frequency" in decision["reasons"]
    limiter = WriteRateLimiter()
    first = limiter.evaluate(plan, now=100.0, session_id="s", record=True)
    assert first["allowed"] is True
    duplicate = limiter.evaluate(plan, now=110.0, session_id="s", record=False)
    assert duplicate["allowed"] is False and duplicate["duplicate_suppressed"]
    import copy
    small_plan = copy.deepcopy(plan)
    small_plan.proposed_value["gdes_w"] = 5
    small_plan.raw_encoded_words = [0, 0, 0, 5, 0, 100, 0, 100]
    assert limiter.evaluate(small_plan, now=110.0, session_id="s",
                            record=False)["duplicate_suppressed"] is True
    big_plan = copy.deepcopy(plan)
    big_plan.proposed_value["gdes_w"] = 50
    big_plan.raw_encoded_words = [0, 0, 0, 50, 0, 100, 0, 100]
    assert limiter.evaluate(big_plan, now=110.0, session_id="s",
                            record=False)["allowed"] is True
    # Max 6 commands/minute enforced over rolling window.
    minute = WriteRateLimiter()
    for index in range(6):
        changed = copy.deepcopy(plan)
        changed.proposed_value["gdes_w"] = 20 * (index + 1)
        decision = minute.evaluate(changed, now=200.0 + index * 6.0,
                                   session_id="s", record=True)
        assert decision["allowed"] is True
    seventh_plan = copy.deepcopy(plan)
    seventh_plan.proposed_value["gdes_w"] = 250
    seventh = minute.evaluate(seventh_plan, now=240.0, session_id="s",
                              record=False)
    assert seventh["allowed"] is False
    assert "max_commands_per_minute_exceeded" in seventh["reasons"]
    session_limited = WriteRateLimiter(WriteRatePolicy(
        min_command_interval_s=0.1, allow_high_frequency=True,
        max_session_commands=2))
    for step in range(3):
        varied = copy.deepcopy(plan)
        varied.proposed_value["gdes_w"] = 20 * (step + 1)
        outcome = session_limited.evaluate(
            varied, now=1.0 + step, session_id="s", record=step < 2)
        if step < 2:
            assert outcome["allowed"]
        else:
            assert outcome["allowed"] is False
            assert "session_command_budget_exhausted" in outcome["reasons"]



def test_isolation_fails_closed_for_real_production_serial_paths(tmp_path):
    for path in ("/dev/ttyUSB0", "/dev/ttyACM0", "/dev/ttyS0",
                 "/dev/serial/by-id/usb-fake",
                 "relative/dev/pts/1", "/dev/null", "/dev/pts/ptmx",
                 "/tmp/pts/1"):
        with pytest.raises(BenchIsolationError):
            validate_bench_isolation(path, require_exists=False)
    with pytest.raises(BenchIsolationError):
        validate_bench_isolation("/dev/pts/999999", require_exists=True)
    with VirtualSerialBench() as bench:
        evidence = validate_bench_isolation(bench.slave_path)
        assert evidence["isolated"] is True
        assert evidence["virtual_pty_slave"] is True
        assert evidence["physical_inverter_connected"] is False
        with pytest.raises(BenchIsolationError):
            validate_bench_isolation(
                bench.slave_path, production_paths=[bench.slave_path])
        link = tmp_path / "production-serial-link"
        link.symlink_to(bench.slave_path)
        with pytest.raises(BenchIsolationError):
            validate_bench_isolation(
                bench.slave_path, production_paths=[link])


def _write_bench_config(tmp_path, slave_path, *, token_path=None, extra=""):
    token_path = token_path or tmp_path / "command-token"
    if not token_path.exists():
        token_path.write_text("bench-command-secret")
        token_path.chmod(0o600)
    now = datetime.now(timezone.utc)
    issued = (now - timedelta(minutes=5)).isoformat()
    expires = (now + timedelta(minutes=30)).isoformat()
    config = tmp_path / f"bench-command-{uuid.uuid4().hex}.toml"
    config.write_text(f'''[server]
bind_address = "127.0.0.1"
port = 18081
protocol = "ari-rtu-command-gateway/1"
command_token_file = "{token_path}"
allowed_clients = ["127.0.0.1/32"]

[bench]
environment = "virtual_serial_bench"
bench_only = true
device_id = "bench_inverter"
firmware = "BENCH-V120005"
slave_id = 1
serial_path = "{slave_path}"
serial_timeout_s = 0.5
serial_min_gap_ms = 20.0

[[grants]]
grant_id = "bench-grant-1"
device_id = "bench_inverter"
slave_id = 1
session_id = "bench-session-1"
function_codes = [16]
register_ranges = [[0x1110, 1], [0x1184, 2], [0x1187, 6], [0x1189, 4]]
issued_at = "{issued}"
expires_at = "{expires}"
max_commands = 50
max_rate_per_minute = 6
operator = "bench-op"
experiment_id = "bench-exp"
[grants.value_ranges]
gdes_w = [-500, 500]
blo_w = [-500, 500]
bup_w = [-500, 500]
timeout_s = [0, 65535]
timeout_action = [0, 1]
energy_storage_mode = [0, 3]
{extra}''')
    return config


def test_command_gateway_config_loads_only_isolated_bench_and_rejects_production(tmp_path):
    with VirtualSerialBench() as bench:
        path = _write_bench_config(tmp_path, bench.slave_path)
        config = load_command_gateway_config(path)
        assert config.bench.serial_path == bench.slave_path
        assert config.policy.device_id == "bench_inverter"
        assert config.bench.isolation["isolated"] is True
        assert len(config.grants) == 1
        assert config.grants[0].function_codes == (16,)
        # Same PTY resolved as a configured production path must fail closed.
        with pytest.raises(Exception) as exc_info:
            load_command_gateway_config(
                path, production_paths=[bench.slave_path])
        assert "isolation" in str(exc_info.value).lower()
        text = path.read_text().replace(
            'serial_min_gap_ms = 20.0',
            'serial_min_gap_ms = 20.0\nproduction_serial_paths = ['
            f'"{bench.slave_path}"]')
        excluded = tmp_path / "excluded-production.toml"
        excluded.write_text(text)
        with pytest.raises(Exception) as exc_info:
            load_command_gateway_config(excluded)
        assert "isolation" in str(exc_info.value).lower()
        bad_device = _write_bench_config(
            tmp_path, bench.slave_path,
            extra="")
        text = bad_device.read_text().replace(
            'device_id = "bench_inverter"', 'device_id = "inverter_lab"')
        bad_device.write_text(text)
        with pytest.raises(Exception) as exc_info:
            load_command_gateway_config(bad_device)
        assert "production" in str(exc_info.value).lower() or "bench" in str(
            exc_info.value).lower()
        # Physical serial path is refused by isolation.
        for bad_path in ("/dev/ttyUSB0", "/dev/serial/by-id/id",
                         "/dev/ttyACM0", "relative/path"):
            bad = _write_bench_config(tmp_path, bad_path)
            with pytest.raises(Exception):
                load_command_gateway_config(bad)
        # Missing isolation labels / non-loopback binds are refused.
        text = path.read_text().replace(
            'environment = "virtual_serial_bench"', 'environment = "production"')
        bad = tmp_path / "bad-env.toml"
        bad.write_text(text)
        with pytest.raises(Exception):
            load_command_gateway_config(bad)
        text = path.read_text().replace(
            'bind_address = "127.0.0.1"', 'bind_address = "0.0.0.0"')
        bad = tmp_path / "bad-bind.toml"
        bad.write_text(text)
        with pytest.raises(Exception):
            load_command_gateway_config(bad)
        text = path.read_text().replace(
            'allowed_clients = ["127.0.0.1/32"]',
            'allowed_clients = ["0.0.0.0/0"]')
        bad = tmp_path / "bad-clients.toml"
        bad.write_text(text)
        with pytest.raises(Exception):
            load_command_gateway_config(bad)
        # Arbitrary register range in grant is refused.
        text = path.read_text().replace(
            'register_ranges = [[0x1110, 1], [0x1184, 2], [0x1187, 6], [0x1189, 4]]',
            'register_ranges = [[0x1104, 1]]')
        bad = tmp_path / "bad-grant.toml"
        bad.write_text(text)
        with pytest.raises(Exception):
            load_command_gateway_config(bad)
        # Long-lived non-short-lived grants are refused.
        long_expiry = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
        text = path.read_text()
        expires_line = [line for line in text.splitlines()
                        if line.startswith("expires_at =")][0]
        text = text.replace(expires_line, f'expires_at = "{long_expiry}"')
        bad = tmp_path / "bad-expiry.toml"
        bad.write_text(text)
        with pytest.raises(Exception) as exc_info:
            load_command_gateway_config(bad)
        assert "short-lived" in str(exc_info.value).lower()
        # CLI --check validates config/isolation/token without binding a socket.
        from ari_sofar.command.cli import main as cli_main
        assert cli_main(["--config", str(path), "--check"]) == 0


# ---- Production gateway boundary and client loopback restriction ----------

def test_production_gateway_rejects_write_requests_and_has_no_command_routes(tmp_path):
    token = _make_token(tmp_path, "production-read-token")
    channel = _channel(
        path=f"/dev/fake-production-{uuid.uuid4().hex}",
        allowlist=None)
    from test_remote_rtu import SerialFactory
    serial_factory = SerialFactory()
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         token_path=token,
                         serial_factories={"inverter_1": serial_factory}) as gateway:
        write_body = {
            "protocol": "ari-rtu-command-gateway/1",
            "request_id": "req-1", "session_id": "sess-1",
            "operation": "write",
            "device_id": "bench_inverter", "firmware": "BENCH-V120005",
            "slave_id": 1,
            "command": _plan().to_dict(),
        }
        for method, path in (
                ("POST", "/v1/command"), ("POST", "/v1/command/session"),
                ("POST", "/v1/write-holding-registers"), ("POST", "/write")):
            status, envelope, raw = _http(
                gateway["port"], method, path, body=write_body,
                token=gateway["token"])
            assert status in (404, 405), (path, status, raw)
        # Production read path still works and never writes.
        status, envelope, _ = _http(
            gateway["port"], "GET", STATUS_ENDPOINT, token=gateway["token"])
        assert status == 200 and envelope["request_status"] == "success"
        read_body = {
            "protocol": READ_PROTOCOL, "request_id": "read-1",
            "channel": "inverter_1", "slave_id": 1,
            "register_address": 0x0404, "quantity": 4,
        }
        status, envelope, _ = _http(
            gateway["port"], "POST", READ_ENDPOINT, body=read_body,
            token=gateway["token"])
        assert status == 200 and envelope["request_status"] == "success"
        serial_requests = serial_factory.instances[0].writes
        assert serial_requests
        assert all(request[1] == FUNCTION_READ_HOLDING_REGISTERS
                   for request in serial_requests)
        assert not any(request[1] in (FUNCTION_WRITE_MULTIPLE_REGISTERS, 6)
                       for request in serial_requests)
        # A production read token cannot authenticate to the command client,
        # and non-loopback command endpoints are refused client-side.
        client = CommandGatewayClient(
            port=gateway["port"], token="production-read-token",
            policy=BenchCommandPolicy())
        with pytest.raises(TransportError):
            client.start_session(session_id="sess-1")
        with pytest.raises(TransportConfigurationError):
            CommandGatewayClient(
                address="192.168.1.50", port=8443,
                token="production-read-token", policy=BenchCommandPolicy())
        # Bench policy/identity also refuses production inverter identities.
        with pytest.raises(ValueError):
            bench_authorization("inverter_home")
        with pytest.raises(ValueError):
            bench_authorization("inverter_lab")


# ---- Separate command gateway auth/session/grants/replay/ownership --------

def test_command_gateway_auth_schema_limits_and_separate_credentials(tmp_path):
    policy = BenchCommandPolicy()
    grants = (make_grant("sess-auth"),)
    with VirtualSerialBench() as bench:
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=grants) as gateway:
            port = gateway["port"]
            start_body = {
                "protocol": "ari-rtu-command-gateway/1",
                "request_id": "start-1", "session_id": "sess-auth",
                "device_id": "bench_inverter",
                "firmware": "BENCH-V120005", "slave_id": 1,
            }
            # Missing/wrong/read-scope credentials fail authentication.
            for token in (None, "wrong-token", "production-read-token"):
                status, envelope, _ = _http(
                    port, "POST", "/v1/command/session", body=start_body,
                    token=token)
                assert status == 401
                assert envelope["error_category"] == "authentication_error"
                assert envelope["physical_transmission"] is False
            # Start session with the separate command credential.
            status, envelope, _ = _http(
                port, "POST", "/v1/command/session", body=start_body,
                token=gateway["token"])
            assert status == 200 and envelope["request_status"] == "success"
            assert envelope["relay_credential_scope"] == "control_write"
            assert envelope["bench_only"] is True
            assert envelope["physical_inverter_connected"] is False
            assert envelope["execution_classification"] == "virtual_serial_bench"
            # Status endpoint reports bench-only policy/isolation.
            status, status_envelope, _ = _http(
                port, "GET", "/v1/command/status", token=gateway["token"])
            assert status == 200 and status_envelope["bench_only"] is True
            assert status_envelope["isolation"]["isolated"] is True
            assert status_envelope["physical_inverter_connected"] is False
            assert status_envelope["policy"]["generic_register_write_interface"] is False
            # Invalid JSON / unsupported fields / protocol / operation.
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/v1/command", body=b"{not json",
                         headers={"Authorization": f"Bearer {gateway['token']}",
                                  "Content-Type": "application/json"})
            response = conn.getresponse()
            payload = json.loads(response.read().decode())
            conn.close()
            assert response.status == 400
            assert payload["error_category"] == "invalid_json"
            write_body = {
                "protocol": "ari-rtu-command-gateway/1",
                "request_id": "write-1", "session_id": "sess-auth",
                "nonce": "nonce-1", "operation": "write",
                "device_id": "bench_inverter",
                "firmware": "BENCH-V120005", "slave_id": 1,
                "command": _plan().to_dict(),
            }
            extra = dict(write_body, raw_address=0x1104)
            status, envelope, _ = _http(
                port, "POST", "/v1/command", body=extra,
                token=gateway["token"])
            assert status == 400
            assert envelope["error_category"] == "invalid_request"
            wrong_protocol = dict(write_body, protocol="wrong/1",
                                  request_id="write-proto")
            status, envelope, _ = _http(
                port, "POST", "/v1/command", body=wrong_protocol,
                token=gateway["token"])
            assert status == 400
            assert envelope["error_category"] in ("unsupported_protocol",
                                                  "invalid_request")
            wrong_operation = dict(write_body, operation="write_arbitrary",
                                   request_id="write-op", nonce="nonce-op")
            status, envelope, _ = _http(
                port, "POST", "/v1/command", body=wrong_operation,
                token=gateway["token"])
            assert status == 400
            # Wrong identity/slave rejected; no serial write occurs.
            before = len(bench.slave.requests)
            for index, mutation in enumerate((
                    {"device_id": "inverter_home"},
                    {"firmware": "V120005"},
                    {"slave_id": 0},
                    {"slave_id": 2})):
                bad = dict(write_body, request_id=f"write-bad-{index}",
                           nonce=f"nonce-bad-{index}", **mutation)
                status, envelope, _ = _http(
                    port, "POST", "/v1/command", body=bad,
                    token=gateway["token"])
                assert status in (400, 403)
                assert envelope["physical_transmission"] is False
            assert len(bench.slave.requests) == before
            # Request body too large -> 413.
            status, envelope, _ = _http(
                port, "POST", "/v1/command",
                body="x" * 9000, token=gateway["token"],
                headers={"Content-Type": "application/json"})
            assert status in (400, 413)


def test_command_gateway_session_lifecycle_grants_replay_duplicate_and_ownership(tmp_path):
    policy = BenchCommandPolicy()
    now = datetime.now(timezone.utc)
    grants = (
        make_grant("sess-main"),
        make_grant("sess-second"),
        make_grant("sess-expired", issued_at=(now - timedelta(hours=2)).isoformat(),
                   expires_at=(now - timedelta(hours=1)).isoformat()),
        make_grant("sess-revoked", revoked=True),
        make_grant("sess-budget", max_commands=1),
        make_grant("sess-rate", max_rate_per_minute=1),
        make_grant("sess-narrow", register_ranges=((0x1110, 1),),
                   value_ranges={"energy_storage_mode": (0, 3)}),
    )
    with VirtualSerialBench() as bench:
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=grants) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            # Expired/revoked grants cannot start sessions.
            for session_id in ("sess-expired", "sess-revoked", "sess-missing"):
                with pytest.raises(TransportConfigurationError) as exc_info:
                    client.start_session(session_id=session_id)
                assert not isinstance(exc_info.value, TransportTimeoutError)
            start = client.start_session(session_id="sess-main")
            assert start["session_id"] == "sess-main"
            with pytest.raises(TransportConfigurationError):
                client.start_session(session_id="sess-main")
            # Another session cannot take ownership while active.
            with pytest.raises(TransportError):
                client.start_session(session_id="sess-second")
            plan = _plan()
            write = client.submit_write(plan, session_id="sess-main",
                                        nonce="nonce-1", request_id="req-1")
            assert write["request_status"] == "success"
            assert write["outcome"] == "accepted"
            assert write["raw_request_hex"]
            assert write["raw_response_hex"]
            assert write["physical_transmission"] is False
            assert write["bench_only"] is True
            assert write["timing"]["serial_latency_ms"] is not None
            assert write["timing"]["serial_min_gap_ms"] == 20.0
            # Duplicate request_id + identical payload returns cached envelope.
            cached = client.submit_write(plan, session_id="sess-main",
                                         nonce="nonce-1", request_id="req-1")
            assert cached.get("duplicate_of_cached") is True
            assert len([r for r in bench.slave.requests
                        if r["parsed_request"].get("function_code") == 16]) == 1
            # Same request_id with different payload conflicts.
            with pytest.raises(TransportError) as exc_info:
                client.submit_write(plan, session_id="sess-main",
                                    nonce="nonce-2", request_id="req-1")
            assert getattr(exc_info.value, "gateway_error_category", None) == (
                "request_id_conflict")
            # Reused nonce is rejected even with a new request id.
            with pytest.raises(TransportConfigurationError):
                client.submit_write(plan, session_id="sess-main",
                                    nonce="nonce-1", request_id="req-2")
            # Out-of-range value rejected by grant.
            bad_target = prepare_command_plan(
                CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
                device_id="bench_inverter", firmware="BENCH-V120005",
                transport="virtual_serial_bench", gdes_w=999, blo_w=0, bup_w=100)
            with pytest.raises(TransportConfigurationError):
                client.submit_write(bad_target, session_id="sess-main",
                                    nonce="nonce-3", request_id="req-3")
            client.stop_session(session_id="sess-main")
            with pytest.raises(TransportConfigurationError):
                client.submit_write(plan, session_id="sess-main",
                                    nonce="nonce-4", request_id="req-4")
            # Narrow grant rejects register range and function code.
            client.start_session(session_id="sess-narrow")
            with pytest.raises(Exception) as exc_info:
                client.submit_write(_plan(), session_id="sess-narrow",
                                    nonce="n-narrow", request_id="r-narrow")
            assert "register" in str(exc_info.value).lower() or \
                "allow" in str(exc_info.value).lower() or \
                "policy" in str(exc_info.value).lower()
            # readback for address not in grant is rejected.
            with pytest.raises(Exception):
                client.readback(0x1187, 6, session_id="sess-narrow")
            client.stop_session(session_id="sess-narrow")
            # Budget exhausted after one write.
            client.start_session(session_id="sess-budget")
            client.submit_write(_plan(), session_id="sess-budget",
                                nonce="nb-1", request_id="rb-1")
            with pytest.raises(TransportConfigurationError):
                client.submit_write(_mode_plan(), session_id="sess-budget",
                                    nonce="nb-2", request_id="rb-2")
            client.stop_session(session_id="sess-budget")
            # Per-minute rate limit.
            client.start_session(session_id="sess-rate")
            client.submit_write(_plan(), session_id="sess-rate",
                                nonce="nr-1", request_id="rr-1")
            with pytest.raises(TransportGatewayBusyError):
                client.submit_write(_mode_plan(), session_id="sess-rate",
                                    nonce="nr-2", request_id="rr-2")
            client.stop_session(session_id="sess-rate")

    # Ownership conflicts: active monitoring owns channel; or existing lease.
    registry = ControlOwnershipRegistry()
    registry.acquire("bench_inverter", READ_ONLY_MONITORING,
                     owner_id="monitor", ttl_s=60.0)
    with VirtualSerialBench() as bench:
        with running_command_gateway(
                tmp_path, bench, policy=policy,
                grants=(make_grant("sess-own"),),
                ownership_registry=registry, monitor_owns_channel=True) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            with pytest.raises(TransportError):
                client.start_session(session_id="sess-own")
            assert bench.slave.requests == []
    registry2 = ControlOwnershipRegistry()
    registry2.acquire("bench_inverter", BENCH_CONTROL, owner_id="other",
                      session_id="other-session", ttl_s=60.0)
    with VirtualSerialBench() as bench:
        with running_command_gateway(
                tmp_path, bench, policy=policy,
                grants=(make_grant("sess-own2"),),
                ownership_registry=registry2) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            with pytest.raises(TransportError):
                client.start_session(session_id="sess-own2")
            assert bench.slave.requests == []


def test_command_gateway_session_expiry_and_clock_advance(tmp_path):
    policy = BenchCommandPolicy()
    now = datetime.now(timezone.utc)
    state = {"wall": now, "mono": 100.0}
    grant = make_grant(
        "sess-exp", issued_at=(now - timedelta(seconds=5)).isoformat(),
        expires_at=(now + timedelta(seconds=10)).isoformat())
    with VirtualSerialBench() as bench:
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=(grant,),
                clock=lambda: state["mono"],
                wall_clock=lambda: state["wall"]) as gateway:
            # Late boundary: session start itself okay; then advance past grant expiry.
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            client.start_session(session_id="sess-exp")
            state["wall"] = now + timedelta(seconds=11)
            state["mono"] += 11.0
            with pytest.raises(TransportConfigurationError):
                client.submit_write(_plan(), session_id="sess-exp",
                                    nonce="ne-1", request_id="re-1")
            status = client.status()
            assert status["sessions"] == []
            assert status["ownership"]["active"] == {}


def test_command_gateway_grant_and_lease_cover_180_minute_session(tmp_path):
    from ari_sofar.command.policy import MAX_GRANT_VALIDITY_S
    assert MAX_GRANT_VALIDITY_S == 11700.0
    policy = BenchCommandPolicy()
    now = datetime.now(timezone.utc)
    state = {"wall": now, "mono": 100.0}
    grant = make_grant(
        "sess-long", issued_at=now.isoformat(),
        expires_at=(now + timedelta(seconds=MAX_GRANT_VALIDITY_S)).isoformat())
    with VirtualSerialBench() as bench:
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=(grant,),
                clock=lambda: state["mono"],
                wall_clock=lambda: state["wall"]) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            client.start_session(session_id="sess-long")
            # The former 3600 s lease cap must no longer terminate a
            # 180-minute session grant prematurely.
            state["wall"] = now + timedelta(seconds=3601)
            state["mono"] += 3601.0
            live = client.status()
            assert [item["session_id"] for item in live["sessions"]] == ["sess-long"]
            # The session still ends at the grant expiry boundary.
            state["wall"] = now + timedelta(seconds=MAX_GRANT_VALIDITY_S + 1)
            state["mono"] += MAX_GRANT_VALIDITY_S + 1 - 3601
            expired = client.status()
            assert expired["sessions"] == []


# ---- End-to-end bench session through HTTP gateway + PTY ------------------

def _session_grant(session_id="sess-bench", **overrides):
    return make_grant(session_id, **overrides)


def test_bench_session_end_to_end_pty_gateway_restoration_and_audit(tmp_path):
    policy = BenchCommandPolicy()
    audit = ControlAuditStore(tmp_path / "control-audit.sqlite")
    try:
        with VirtualSerialBench() as bench:
            grant = _session_grant("sess-bench")
            with running_command_gateway(
                    tmp_path, bench, policy=policy, grants=(grant,),
                    audit_store=audit) as gateway:
                client = CommandGatewayClient(
                    port=gateway["port"], token=gateway["token"],
                    policy=policy)
                session = BenchControlSession(
                    client=client,
                    authorization=bench_authorization(policy.device_id),
                    watchdog=SimulatedWatchdog(timeout_s=300,
                                               fallback_action=0),
                    audit_store=audit, session_id="sess-bench")
                result = session.run(
                    target={"gdes_w": 0, "blo_w": 100, "bup_w": 100})
                assert result["status"] == "BENCH_COMPLETED_RESTORED", result
                assert result["state"] == "AUTONOMOUS"
                assert result["execution_classification"] == (
                    "virtual_serial_bench")
                assert result["physical_transmission"] is False
                assert result["physical_inverter_connected"] is False
                assert result["physical_behaviour_proven"] is False
                assert result["readiness"]["overall_status"] == "READY"
                assert result["readiness"]["physical_control_locked"] is True
                assert result["audit_chain_valid"] is True
                # Bank restored to original snapshot via real PTY writes.
                configuration = bench.bank.read_configuration()
                assert configuration["energy_storage_mode"] == 0
                assert configuration["timeout_s"] == 0
                assert configuration["timeout_action"] == 0
                assert configuration["gdes_w"] == 0
                assert configuration["blo_w"] == 0
                assert configuration["bup_w"] == 0
                # Every write and readback crossed the PTY with valid frames.
                assert len(bench.slave.requests) >= 10
                assert all(item["parsed_request"].get("crc_valid")
                           for item in bench.slave.requests)
                writes = [
                    item for item in bench.slave.requests
                    if item["parsed_request"].get("function_code") == 0x10
                ]
                assert len(writes) == 6  # 3 activation + 3 restoration writes
                ranges = {(item["parsed_request"]["register_address"],
                           item["parsed_request"]["quantity"])
                          for item in writes}
                assert ranges == {(0x1184, 2), (0x1187, 6), (0x1110, 1)}
                for item in bench.slave.requests:
                    assert item["execution_classification"] == (
                        "virtual_serial_bench")
                    assert item["physical_transmission"] is False
                # Response timing/raw evidence and commands were audited.
                commands = [
                    report for report in result["commands"]
                ]
                assert len(commands) == 6  # 3 activation + 3 restoration
                for index, report in enumerate(commands):
                    envelope = report["execution"]["gateway_response"]
                    raw_request = envelope["raw_request_hex"]
                    raw_response = envelope["raw_response_hex"]
                    assert any(item["raw_request_hex"] == raw_request and
                               item["raw_response_hex"] == raw_response
                               for item in bench.slave.requests)
                    assert envelope["timing"]["serial_latency_ms"] is not None
                    assert envelope["timing"]["configured_min_gap_ms"] == 20.0
                # Audit session chain and command rows carry bench evidence.
                events = audit.events(result["audit_session_id"])
                assert audit.verify_chain(result["audit_session_id"]) is True
                event_types = [event["event_type"] for event in events]
                assert "readiness_evaluated" in event_types
                assert "bench_gateway_session_started" in event_types
                assert "bench_original_configuration_captured" in event_types
                assert "bench_command_executed" in event_types
                for event in events:
                    assert event["payload"].get("physical_transmission") is False
                    classification = event["payload"].get(
                        "execution_classification")
                    if classification is not None:
                        assert classification == "virtual_serial_bench"
                rows = audit.commands(result["audit_session_id"])
                assert len(rows) == 6
                for row in rows:
                    assert row["physical_transmission"] is False
                    assert row["execution_classification"] == (
                        "virtual_serial_bench")
                    assert row["bench_transaction"]["bench_only"] is True
                    assert row["bench_transaction"]["physical_transmission"] is False
                    assert row["bench_transaction"]["raw_request_hex"]
                    assert row["bench_transaction"]["raw_response_hex"]
                    assert row["bench_transaction"]["response_duration_ms"] is not None
                session_record = audit.session(result["audit_session_id"])
                assert session_record["authorization"]["execution_classification"] == (
                    "virtual_serial_bench")
                assert result["restoration"]["confirmation"]["confirmed"] is True
                assert result["restoration"]["plan"]["restoration_order_physically_unverified"] is True
                # Readback reconciled independently after each write.
                assert all(
                    report["execution"]["readback"]["matched"]
                    for report in commands)
    finally:
        audit.close()


def test_bench_session_combined_battery_bounds_and_optional_fc06(tmp_path):
    policy = BenchCommandPolicy(allow_fc06=True)
    with VirtualSerialBench(allow_fc06=True) as bench:
        grant = _session_grant("sess-fc06", function_codes=(16, 6))
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=(grant,)) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            # Default FC06 disabled on a separate policy.
            default_policy = BenchCommandPolicy()
            with pytest.raises(BenchPolicyError):
                default_policy.validate_command(
                    _mode_plan(function_code=6).to_dict(), slave_id=1)
            session = BenchControlSession(
                client=client,
                authorization=bench_authorization(policy.device_id),
                watchdog=SimulatedWatchdog(timeout_s=300),
                session_id="sess-fc06")
            result = session.run(
                target={"gdes_w": 0, "blo_w": 100, "bup_w": 200},
                include_battery_bounds=True, fc06_mode=True)
            assert result["status"] == "BENCH_COMPLETED_RESTORED", result
            fc16 = [
                item for item in bench.slave.requests
                if item["parsed_request"].get("function_code") == 16
            ]
            assert any(item["parsed_request"]["register_address"] == 0x1189
                       and item["parsed_request"]["quantity"] == 4
                       and item["parsed_request"]["words"] == [0, 100, 0, 200]
                       for item in fc16)
            fc06 = [
                item for item in bench.slave.requests
                if item["parsed_request"].get("function_code") == 6
            ]
            assert len(fc06) >= 1
            assert fc06[0]["parsed_request"]["register_address"] == 0x1110
            assert fc06[0]["parsed_request"]["value"] == 3
            assert bench.bank.get_u16(0x1110) == 0
            assert bench.bank.read_configuration()["blo_w"] == 0
            assert result["audit_chain_valid"] if "audit_chain_valid" in result else True
            # FC06 remains rejected on default policy/transport.
            with pytest.raises(BenchPolicyError):
                BenchCommandPolicy().validate_command(
                    _mode_plan(function_code=6).to_dict(), slave_id=1)
            transport = ModbusRtuTransport(
                f"/dev/fake-fc06-{uuid.uuid4().hex}", allow_writes=True,
                write_allowlist=((0x1110, 1),), allow_fc06=False,
                open_now=False, serial_factory=lambda *a: None)
            try:
                with pytest.raises(TransportConfigurationError):
                    transport.write_single_register(0x1110, 3)
            finally:
                transport.disconnect()


def _direct_write(client, plan, *, session_id, nonce=None, request_id=None):
    return client.submit_write(
        plan, session_id=session_id, nonce=nonce or str(uuid.uuid4()),
        request_id=request_id or str(uuid.uuid4()))


def test_pty_faults_unknown_outcome_no_retry_quarantine_and_exception(tmp_path):
    policy = BenchCommandPolicy()
    plan = _plan()
    # Drop request -> timeout, unknown outcome, no apply, no retry; quarantine.
    with VirtualSerialBench() as bench:
        grant = _session_grant("sess-fault")
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=(grant,),
                server_overrides={"request_timeout_s": 5.0}) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            client.start_session(session_id="sess-fault")
            bench.slave.queue_fault("drop_request")
            with pytest.raises(TransportTimeoutError) as exc_info:
                _direct_write(client, plan, session_id="sess-fault",
                              nonce="nf-1", request_id="rf-1")
            envelope = getattr(exc_info.value, "gateway_envelope", {})
            assert envelope.get("error_category") == "write_outcome_unknown"
            assert envelope.get("outcome_unknown") is True
            assert envelope.get("serial_transmission") is True
            assert envelope.get("physical_transmission") is False
            assert envelope.get("execution_classification") == "virtual_serial_bench"
            write_requests = [
                item for item in bench.slave.requests
                if item["parsed_request"].get("function_code") == 16
            ]
            assert len(write_requests) == 1  # no automatic retry
            assert bench.bank.read_configuration()["blo_w"] == 0
            assert client.diagnostics()["retries_performed"] == 0
            # Immediate next request is rejected by quarantine, not transmitted.
            with pytest.raises(Exception) as exc_info:
                client.readback(0x1187, 6, session_id="sess-fault",
                                nonce="nf-2", request_id="rf-2")
            assert "quarantin" in str(exc_info.value).lower() or \
                "busy" in str(exc_info.value).lower()
            assert len(bench.slave.requests) == 1
            time.sleep(0.2)
            recovered = client.readback(0x1187, 6, session_id="sess-fault",
                                        nonce="nf-3", request_id="rf-3")
            assert recovered["raw_words"] == [0, 0, 0, 0, 0, 0]
            # Modbus exception: not applied, but channel is not quarantined.
            bench.slave.queue_fault("modbus_exception")
            with pytest.raises(TransportModbusExceptionError) as exc_info:
                _direct_write(client, plan, session_id="sess-fault",
                              nonce="nf-4", request_id="rf-4")
            envelope = getattr(exc_info.value, "gateway_envelope", {})
            assert envelope.get("error_category") == "modbus_exception"
            assert envelope.get("outcome_unknown") is False
            assert envelope.get("modbus_exception_code") == 2
            assert bench.bank.read_configuration()["blo_w"] == 0
            # Next write after exception succeeds (exception is a valid response).
            accepted = _direct_write(client, plan, session_id="sess-fault",
                                     nonce="nf-5", request_id="rf-5")
            assert accepted["request_status"] == "success"
            client.stop_session(session_id="sess-fault")

    # Apply then drop response -> bank changed but outcome unknown; no retry.
    with VirtualSerialBench() as bench:
        grant = _session_grant("sess-apply")
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=(grant,)) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            client.start_session(session_id="sess-apply")
            bench.slave.queue_fault("apply_then_drop_response")
            with pytest.raises(TransportTimeoutError) as exc_info:
                _direct_write(client, plan, session_id="sess-apply",
                              nonce="na-1", request_id="ra-1")
            envelope = getattr(exc_info.value, "gateway_envelope", {})
            assert envelope.get("outcome_unknown") is True
            assert bench.bank.read_configuration()["blo_w"] == 100
            write_requests = [
                item for item in bench.slave.requests
                if item["parsed_request"].get("function_code") == 16
            ]
            assert len(write_requests) == 1
            client.stop_session(session_id="sess-apply")

    # Corrupt CRC / echo mismatch / truncated are unknown outcomes, no retry.
    for fault in ("corrupt_crc", "echo_mismatch", "truncated_response",
                  "oversized_response"):
        with VirtualSerialBench() as bench:
            grant = _session_grant(f"sess-{fault}")
            with running_command_gateway(
                    tmp_path, bench, policy=policy, grants=(grant,)) as gateway:
                client = CommandGatewayClient(
                    port=gateway["port"], token=gateway["token"],
                    policy=policy)
                client.start_session(session_id=f"sess-{fault}")
                bench.slave.queue_fault(fault)
                with pytest.raises(Exception) as exc_info:
                    _direct_write(client, plan, session_id=f"sess-{fault}",
                                  nonce=f"n-{fault}", request_id=f"r-{fault}")
                envelope = getattr(exc_info.value, "gateway_envelope", {})
                assert envelope.get("outcome_unknown") is True, (fault, envelope)
                assert envelope.get("error_category") == "write_outcome_unknown"
                write_requests = [
                    item for item in bench.slave.requests
                    if item["parsed_request"].get("function_code") == 16
                ]
                assert len(write_requests) == 1, fault
                client.stop_session(session_id=f"sess-{fault}")


def test_delayed_response_timeout_and_readback_errors_fail_closed(tmp_path):
    policy = BenchCommandPolicy()
    with VirtualSerialBench(response_delay_s=0.8) as bench:
        grant = _session_grant("sess-delay")
        with running_command_gateway(
                tmp_path, bench, policy=policy, grants=(grant,)) as gateway:
            client = CommandGatewayClient(
                port=gateway["port"], token=gateway["token"], policy=policy)
            client.start_session(session_id="sess-delay")
            # Gateway serial timeout is 0.4s; response delay 0.8s -> unknown.
            with pytest.raises(TransportTimeoutError) as exc_info:
                _direct_write(client, _plan(), session_id="sess-delay",
                              nonce="nd-1", request_id="rd-1")
            envelope = getattr(exc_info.value, "gateway_envelope", {})
            assert envelope.get("error_category") == "write_outcome_unknown"
            assert envelope.get("outcome_unknown") is True
            assert len([r for r in bench.slave.requests
                        if r["parsed_request"].get("function_code") == 16]) == 1
            client.stop_session(session_id="sess-delay")

    # Readback mismatch and readback communication failure in a bench session.
    with VirtualSerialBench() as bench:
        bench.bank.clamp_overrides = {"bup_w": 250}
        grant = _session_grant("sess-mismatch")
        audit = ControlAuditStore(tmp_path / "mismatch-audit.sqlite")
        try:
            with running_command_gateway(
                    tmp_path, bench, policy=policy, grants=(grant,),
                    audit_store=audit) as gateway:
                client = CommandGatewayClient(
                    port=gateway["port"], token=gateway["token"],
                    policy=policy)
                session = BenchControlSession(
                    client=client,
                    authorization=bench_authorization(policy.device_id),
                    watchdog=SimulatedWatchdog(timeout_s=300),
                    audit_store=audit, session_id="sess-mismatch")
                result = session.run(
                    target={"gdes_w": 0, "blo_w": 100, "bup_w": 100})
                assert result["status"] == "READBACK_MISMATCH"
                assert result["state"] == "READBACK_MISMATCH"
                assert result["audit_chain_valid"] is True
                assert result["physical_transmission"] is False
                mismatches = [
                    item["execution"] for item in result["commands"]
                    if item["execution"].get("status") == "readback_mismatch"
                ]
                assert len(mismatches) == 1
                mismatch = mismatches[0]
                assert mismatch["plan"]["register_address"] == 0x1187
                assert mismatch["readback"]["decoded"]["bup_w"] == 250
                assert mismatch["readback"]["expected"]["bup_w"] == 100
        finally:
            audit.close()

    # Inject a readback communication failure after gateway write success.
    from ari_sofar.transport.errors import TransportConnectionLostError
    with VirtualSerialBench() as bench:
        grant = _session_grant("sess-rb-fail")
        audit = ControlAuditStore(tmp_path / "rbfail-audit.sqlite")
        try:
            with running_command_gateway(
                    tmp_path, bench, policy=policy, grants=(grant,),
                    audit_store=audit) as gateway:
                client = CommandGatewayClient(
                    port=gateway["port"], token=gateway["token"],
                    policy=policy)
                session = BenchControlSession(
                    client=client,
                    authorization=bench_authorization(policy.device_id),
                    watchdog=SimulatedWatchdog(timeout_s=300),
                    audit_store=audit, session_id="sess-rb-fail")
                original_readback = client.readback
                calls = {"count": 0}

                def failing_readback(*args, **kwargs):
                    calls["count"] += 1
                    if calls["count"] <= 3:
                        return original_readback(*args, **kwargs)
                    raise CommandGatewayClientError(
                        "injected readback communication failure",
                        category="communication_error")

                client.readback = failing_readback
                result = session.run(
                    target={"gdes_w": 0, "blo_w": 100, "bup_w": 100})
                assert result["status"] == "COMMUNICATION_LOST"
                assert result["state"] == "COMMUNICATION_LOST"
                assert result["execution"]["status"] == (
                    "readback_communication_failed")
                assert result["physical_transmission"] is False
                assert len([r for r in bench.slave.requests
                            if r["parsed_request"].get("function_code") == 16]) == 1
        finally:
            audit.close()


def test_bench_watchdog_timeout_restoration_failure_and_readback_mismatch_restore_policy(tmp_path):
    policy = BenchCommandPolicy()
    from ari_sofar.control.audit import ControlAuditStore
    with VirtualSerialBench() as bench:
        grant = _session_grant("sess-watchdog")
        audit = ControlAuditStore(tmp_path / "watchdog-audit.sqlite")
        try:
            with running_command_gateway(
                    tmp_path, bench, policy=policy, grants=(grant,),
                    audit_store=audit) as gateway:
                client = CommandGatewayClient(
                    port=gateway["port"], token=gateway["token"],
                    policy=policy)
                session = BenchControlSession(
                    client=client,
                    authorization=bench_authorization(policy.device_id),
                    watchdog=SimulatedWatchdog(timeout_s=300,
                                               fallback_action=0),
                    audit_store=audit, session_id="sess-watchdog")
                result = session.run(
                    target={"gdes_w": 0, "blo_w": 100, "bup_w": 100},
                    failure_scenario="watchdog_timeout")
                assert result["status"] == "WATCHDOG_TIMEOUT"
                assert result["state"] == "WATCHDOG_TIMEOUT"
                assert result["physical_transmission"] is False
                assert result["watchdog_event"]["simulated_only"] is True
                assert result["audit_chain_valid"] is True
        finally:
            audit.close()

    # Restoration failure: inject a Modbus exception on the first restoration write.
    with VirtualSerialBench() as bench:
        grant = _session_grant("sess-restfail")
        audit = ControlAuditStore(tmp_path / "restfail-audit.sqlite")
        try:
            with running_command_gateway(
                    tmp_path, bench, policy=policy, grants=(grant,),
                    audit_store=audit) as gateway:
                client = CommandGatewayClient(
                    port=gateway["port"], token=gateway["token"],
                    policy=policy)
                session = BenchControlSession(
                    client=client,
                    authorization=bench_authorization(policy.device_id),
                    watchdog=SimulatedWatchdog(timeout_s=300),
                    audit_store=audit, session_id="sess-restfail")
                original_submit = client.submit_write
                calls = {"count": 0}

                def failing_submit(plan, **kwargs):
                    if isinstance(plan, dict):
                        address = plan.get("register_address")
                    else:
                        address = plan.register_address
                    # Activation writes: timeout(0x1184), passive(0x1187), mode(0x1110).
                    # The next 0x1184 write belongs to restoration.
                    if address == 0x1184:
                        calls["count"] += 1
                        if calls["count"] == 2:
                            bench.slave.queue_fault("modbus_exception")
                    return original_submit(plan, **kwargs)

                client.submit_write = failing_submit
                result = session.run(
                    target={"gdes_w": 0, "blo_w": 100, "bup_w": 100})
                assert result["status"] == "RESTORATION_FAILED", result
                assert result["state"] == "RESTORATION_FAILED"
                assert result["physical_transmission"] is False
                assert result["audit_chain_valid"] is True
                assert result["restoration"]["no_retry_performed"] is True
        finally:
            audit.close()

    # Synthetic emulated slave watchdog is explicitly not physical evidence.
    bank = SimulatedRegisterBank()
    bank.set_u16(0x1184, 20)
    bank.set_u16(0x1185, 1)
    bank.set_u16(0x1110, 0)
    emulator = ModbusRtuSlaveEmulator(None, slave_id=1, register_bank=bank)
    emulator._watchdog_previous_mode = 0
    bank.apply_bench_write(address=0x1110, words=[3])
    emulator._record_write_watchdog_activity(address=0x1110, words=[3])
    event = emulator.emulated_watchdog_tick(
        now=emulator.clock() + 21.0)
    assert event is not None
    assert event["emulated_inverter_watchdog"] is True
    assert event["physical_behaviour_unverified"] is True
    assert event["resulting_storage_mode"] == 0
    assert event["physical_transmission"] is False
    assert event["execution_classification"] == "virtual_serial_bench"


# ---- Audit separation ------------------------------------------------------

def test_control_audit_rejects_physical_classification_and_accepts_bench(tmp_path):
    audit = ControlAuditStore(tmp_path / "audit-separation.sqlite")
    try:
        with pytest.raises(ValueError):
            audit.begin_session(device_id="bench_inverter", firmware="BENCH-V120005",
                                operator="op",
                                execution_classification="physical_inverter")
        session = audit.begin_session(
            device_id="bench_inverter", firmware="BENCH-V120005",
            operator="op", execution_classification="virtual_serial_bench")
        with pytest.raises(ValueError):
            audit.record_event(session, "bad", {
                "execution_classification": "physical_inverter",
                "physical_transmission": False})
        with pytest.raises(ValueError):
            audit.record_event(session, "bad2", {"physical_transmission": True})
        with pytest.raises(ValueError):
            audit.record_command(
                session, command=_plan(),
                execution_classification="physical_inverter")
        plan = _plan()
        audit.record_command(
            session, command=plan,
            simulated_transmission_result={"raw_request_hex": "01 10"},
            execution_classification="virtual_serial_bench",
            bench_transaction={"raw_request_hex": "01 10",
                               "raw_response_hex": "01 10",
                               "physical_transmission": False,
                               "bench_only": True})
        rows = audit.commands(session)
        assert rows[0]["execution_classification"] == "virtual_serial_bench"
        assert rows[0]["bench_transaction"]["raw_request_hex"] == "01 10"
        assert rows[0]["physical_transmission"] is False
        assert audit.verify_chain(session) is True
        # Existing unit_simulation default remains compatible.
        unit_session = audit.begin_session(
            device_id="inverter_home", firmware="V120005", operator="op")
        stored = audit.session(unit_session)
        assert stored["authorization"]["execution_classification"] == (
            "unit_simulation")
        audit.record_command(unit_session, command=_plan("inverter_home",
                                                         "V120005"))
        assert audit.commands(unit_session)[0]["execution_classification"] == (
            "unit_simulation")
    finally:
        audit.close()


def test_existing_unit_simulation_and_control_packages_remain_transport_free():
    from ari_sofar.control.sandbox import SimulatedControlSession
    # Existing Pure simulator remains unchanged in shape.
    bank = SimulatedRegisterBank()
    result = SimulatedControlSession(
        frame=build_synthetic_bench_frame("inverter_home", "V120005"),
        device_id="inverter_home", firmware="V120005",
        transport="remote_rtu", capability_evidence=BENCH_CAPABILITY_EVIDENCE,
        operator_authorization=OperatorAuthorization(
            authorization_id="a", operator="op", device_id="inverter_home",
            experiment_id="exp", scope="single_experiment_write",
            issued_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
            expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            max_commands=20, max_gdes_w=500, max_battery_w=500),
        simulated_device=bank).run()
    assert result["physical_transmission"] is False
    assert result["simulated_only"] is True
