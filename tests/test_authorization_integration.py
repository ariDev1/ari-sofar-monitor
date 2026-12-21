"""Isolated subprocess integration for authorization contract compatibility.

Runs the real CLI service against a synthetic SQLite database and a loopback
fake gateway/serial (no physical inverter or production configuration).
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

from aiohttp import web
import pytest

from ari_sofar.gateway.config import (
    GatewayAllowInterval, GatewayChannelConfig, GatewayCommandConfig,
    GatewayCommandRule, GatewayConfig, GatewayServerConfig,
)
from ari_sofar.gateway.protocol import PROTOCOL_VERSION
from ari_sofar.gateway.server import create_gateway_app

from test_unbalanced_support_physical import (
    CommandSerial, CommandSerialFactory, ROOT, _make_physical_service,
    _seed_remote_power_evidence, _seed_zero_schedule,
)

TEST_SERIAL = "/dev/serial/by-id/usb-FAKE-INTEGRATION-if00-port0"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write_owner_file(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o600)
    return path


def _http_json(port: int, method: str, path: str, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(f"http://127.0.0.1:{port}{path}", method=method,
                      data=data,
                      headers={"Accept": "application/json",
                               **({"Content-Type": "application/json"}
                                  if body is not None else {})})
    with urlopen(request, timeout=10) as response:
        return response.status, json.load(response)


def _start_fake_gateway(tmp_path: Path):
    read_token = _write_owner_file(tmp_path / "read.token", "integration-read-token")
    command_token = _write_owner_file(
        tmp_path / "command.token", "integration-command-token")
    channel = GatewayChannelConfig(
        id="inverter_1", serial_path=TEST_SERIAL, slave_ids=(1,),
        allowlist=tuple(
            GatewayAllowInterval(1, address, 125)
            for address in range(0x0400, 0x0700, 125)))
    server = GatewayServerConfig(
        bind_address="127.0.0.1", port=8080,
        protocol_version=PROTOCOL_VERSION, token_file=str(read_token),
        allowed_clients=("127.0.0.1/32",))
    remote_bounds = (
        ("power_control_flags", (0, 7)),
        ("active_export_limit_raw", (0, 1000)),
        ("active_import_limit_raw", (0, 1000)),
        ("reactive_power_setpoint_raw", (-1000, 1000)),
        ("power_factor_setpoint_raw", (-100, 100)),
    )
    schedule_bounds = (
        ("gdes_w", (-500, 400)), ("blo_w", (-200, 400)),
        ("bup_w", (0, 400)))
    command = GatewayCommandConfig(
        token_file=str(command_token), channel="inverter_1", slave_id=1,
        device_id="inverter_home", firmware="V120005",
        protocol_version="01.36", expected_serial_path=TEST_SERIAL,
        rules=(
            GatewayCommandRule(0x1038, 1, 16, allowed_values=(0, 1)),
            GatewayCommandRule(0x1105, 5, 16, remote_bounds=remote_bounds),
            GatewayCommandRule(0x1110, 1, 16, allowed_values=(0, 3)),
            GatewayCommandRule(0x1187, 6, 16, schedule_bounds=schedule_bounds),
        ))
    config = GatewayConfig(server=server, channels={"inverter_1": channel},
                           command=command)
    serial = CommandSerial()
    serial.registers[0x0404] = 2
    factory = CommandSerialFactory(serial)
    app = create_gateway_app(
        config, token="integration-read-token",
        command_token="integration-command-token",
        serial_factories={"inverter_1": factory})
    loop = asyncio.new_event_loop()
    ready = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            ready["port"] = site._server.sockets[0].getsockname()[1]
            ready["runner"] = runner

        loop.run_until_complete(start())
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while "port" not in ready and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "port" in ready, "fake gateway failed to start"

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        if "runner" in ready:
            loop.run_until_complete(ready["runner"].cleanup())
        loop.close()

    return {"port": ready["port"], "stop": stop,
            "read_token": read_token, "command_token": command_token}


def _monitor_config(tmp_path: Path, database: Path, gateway_port: int,
                    read_token: Path) -> Path:
    config = tmp_path / "monitor.toml"
    config.write_text(f'''
database = "{database}"
catalogue = "{ROOT / 'registers/sofar_hyd_g3.toml'}"
retention_hours = 24

[[devices]]
id = "inverter_home"
name = "ARI synthetic integration"
model = "HYD 10KTL-3PH"
firmware = "V120005"
protocol_version = "01.36"
inverter_serial = "SP2ESYNTHETIC"
logger_firmware = "LSW3_SYNTHETIC"
control_enabled = true
control_commissioned_commands = [
  "operating_mode", "passive_schedule", "remote_power_block",
  "feed_in_limit", "remote_on_off",
]
transport = "remote_rtu"
address = "127.0.0.1"
port = {gateway_port}
gateway_channel = "inverter_1"
slave_id = 1
use_tls = false
token_file = "{read_token}"
network_timeout_s = 4.0
poll_interval = 0.5
enabled = true
catalogue = "sofar_hyd_g3_v06"
state_policy = "adaptive"
dc_bus_policy = "adaptive"
diagnostics_policy = "disabled"
''')
    config.chmod(0o600)
    return config


def test_isolated_service_authorization_contract_workflow(tmp_path, monkeypatch):
    gateway = _start_fake_gateway(tmp_path)
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    config_path = _monitor_config(
        tmp_path, production, gateway["port"], gateway["read_token"])
    auth_path = tmp_path / "physical-command-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": gateway["port"],
        "expected_serial_path": TEST_SERIAL,
        "command_token_file": str(gateway["command_token"]),
    }))
    template_path.chmod(0o600)
    port = _free_port()
    log_path = tmp_path / "monitor.log"
    env = dict(os.environ)
    env["ARI_SOFAR_PHYSICAL_AUTHORIZATION"] = str(auth_path)
    env.pop("ARI_SOFAR_WEB_TOKEN", None)
    process = None
    try:
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                [str(ROOT / ".venv/bin/python"), "-m", "ari_sofar.cli",
                 "--config", str(config_path), "serve",
                 "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True)
            deadline = time.monotonic() + 25
            last_error = None
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    status, version = _http_json(port, "GET", "/api/v1/version")
                    if status == 200:
                        break
                except (URLError, OSError, TimeoutError) as exc:
                    last_error = exc
                time.sleep(0.1)
            else:
                pytest.fail("isolated monitor service did not become ready")
            assert process.poll() is None, (
                "isolated monitor exited; log: " + log_path.read_text(
                    errors="replace")[-3000:])
            assert version["api"] == "v1"

            status, state = _http_json(
                port, "GET",
                "/api/v1/ems/devices/inverter_home/control")
            assert status == 200
            setup = state["manual_research"]["authorization_setup"]
            assert setup["authorization_contract"] == "interactive_authorization_v2"
            assert "extended_passive_schedule" in setup["request_fields"]
            cap = setup["extended_passive_schedule"]
            assert cap["available"] is False and cap["offered"] is False
            assert cap["default_enabled"] is False and cap["explicit_opt_in"] is True
            assert cap["physical_semantics_resolved"] is False
            assert cap["gateway_rule_verified"] is False
            # The fake deployed gateway really has only the six-word rule, not 10.
            request = Request(
                f"http://127.0.0.1:{gateway['port']}/v1/status",
                headers={"Authorization": "Bearer integration-read-token"})
            with urlopen(request, timeout=5) as response:
                gateway_status = json.load(response)
            assert [rule["width"] for rule in
                    gateway_status["command"]["rules"]
                    if rule["register_address"] == 0x1187] == [6]

            # Static frontend is served by the same service and contains the
            # explicit contract negotiation and conditional request field.
            with urlopen(f"http://127.0.0.1:{port}/static/js/inverter-control.js",
                         timeout=5) as response:
                script = response.read().decode("utf-8")
            assert "interactive_authorization_v2" in script
            assert "BACKEND_AUTHORIZATION_CONTRACT" in script
            assert "supportsExtendedField" in script

            base_auth = {
                "operator": "integration-operator",
                "experiment_id": "isolated-authorization-workflow",
                "max_commands": 6,
                "max_session_duration_s": 300,
                "validity_s": 1200,
                "operator_on_site": True,
                "independent_shutdown_ready": True,
                "explicit_write_authorization": True,
            }
            # Legacy body without the new field succeeds end-to-end.
            status, created = _http_json(
                port, "POST",
                "/api/v1/ems/devices/inverter_home/control/authorization",
                base_auth)
            assert status == 200 and created["request_status"] == "success", created
            assert auth_path.exists() and (auth_path.stat().st_mode & 0o077) == 0
            assert {scope["kind"] for scope in created["authorization"][
                "allowed_commands"]} == {
                "operating_mode", "passive_schedule", "remote_power_block"}
            status, started = _http_json(
                port, "POST",
                "/api/v1/ems/devices/inverter_home/control/session",
                {"operator": "integration-operator",
                 "experiment_id": "isolated-authorization-workflow"})
            assert status == 200 and started["request_status"] == "success", started
            status, ended = _http_json(
                port, "POST",
                "/api/v1/ems/devices/inverter_home/control/session/end",
                {"revoke_authorization": True})
            assert status == 200 and ended["request_status"] == "success", ended
            assert not auth_path.exists()

            # Explicit false also succeeds with six-word scopes only.
            status, created_false = _http_json(
                port, "POST",
                "/api/v1/ems/devices/inverter_home/control/authorization",
                {**base_auth, "extended_passive_schedule": False})
            assert status == 200 and created_false["request_status"] == "success"
            assert "passive_schedule_extended" not in {
                scope["kind"] for scope in created_false["authorization"][
                    "allowed_commands"]}
            _http_json(port, "POST",
                       "/api/v1/ems/devices/inverter_home/control/authorization/revoke",
                       {})

            # Explicit true is strictly refused while gateway/semantics are not
            # verified and never creates an authorization file.
            status, refused_true = _http_json(
                port, "POST",
                "/api/v1/ems/devices/inverter_home/control/authorization",
                {**base_auth, "extended_passive_schedule": True})
            assert status == 200 and refused_true["request_status"] == "failure"
            assert refused_true["error_category"] == (
                "extended_passive_schedule_unavailable")
            assert not auth_path.exists()
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        gateway["stop"]()
