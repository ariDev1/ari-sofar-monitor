"""Simulated end-to-end acceptance for gateway + remote_rtu + acquisition."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import select
import shutil
import sqlite3
import threading
import time
import urllib.request
import uuid

from aiohttp import web
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.storage import Store
from ari_sofar.transport.modbus_rtu import ModbusRtuTransport, reset_channel_timing_for_tests
from ari_sofar.transport.remote_rtu import RemoteRtuTransport
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME
from ari_sofar.web.queries import EvidenceQueries

from test_modbus_rtu import FakeSerial, frame
from test_modbus_rtu_integration import (BASE_CATALOGUE, WORDS,
                                         SimpleWordTransport, WordMapFactory,
                                         _normalise_timestamps,
                                         _solarman_device, _rtu_device)
from test_remote_rtu import (GatewayAllowInterval, GatewaySerial,
                             SerialFactory, _channel, _client, _make_token,
                             _http_request, running_gateway, READ_ENDPOINT)

ROOT = Path(__file__).parents[1]
CATALOGUE_PATH = str(ROOT / "registers/sofar_hyd_g3.toml")


def test_gateway_with_pseudo_terminal_and_actual_pyserial(tmp_path):
    pytest.importorskip("serial")
    master_fd, slave_fd = os.openpty()
    slave_path = os.ttyname(slave_fd)
    stop = threading.Event()
    requests = []
    words = {0x0404: 2, 0x0405: 1, 0x0406: 3, 0x0407: 4}

    def simulator():
        buffer = bytearray()
        while not stop.is_set():
            ready, _, _ = select.select([master_fd], [], [], 0.05)
            if not ready:
                continue
            try:
                buffer.extend(os.read(master_fd, 256))
            except OSError:
                break
            while len(buffer) >= 8:
                request = bytes(buffer[:8])
                del buffer[:8]
                if request[1] != 3:
                    continue
                address = int.from_bytes(request[2:4], "big")
                quantity = int.from_bytes(request[4:6], "big")
                requests.append(request)
                response_words = [words.get(address + offset, 0)
                                  for offset in range(quantity)]
                os.write(master_fd, frame(response_words, slave=request[0]))

    thread = threading.Thread(target=simulator, daemon=True)
    thread.start()
    token = _make_token(tmp_path)
    channel = _channel(path=slave_path, serial_timeout_s=0.5,
                       allowlist=(GatewayAllowInterval(1, 0x0404, 4),))
    try:
        with running_gateway(tmp_path, channels={"inverter_1": channel},
                             token_path=token) as gateway:
            client = _client(gateway["port"], token, use_tls=False,
                             network_timeout_s=2.0)
            try:
                assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
                diagnostics = client.diagnostics()
                assert diagnostics["last_gateway_reachable"] is True
                assert len(requests) == 1
                assert requests[0][:6] == bytes.fromhex("01 03 04 04 00 04")
                # Gateway does not poll autonomously while idle.
                time.sleep(0.15)
                assert len(requests) == 1
            finally:
                client.disconnect()
    finally:
        stop.set()
        thread.join(2)
        try:
            os.close(master_fd)
        except OSError:
            pass
        try:
            os.close(slave_fd)
        except OSError:
            pass


def test_equivalent_raw_evidence_across_solarman_local_rtu_and_remote_rtu(tmp_path):
    token = _make_token(tmp_path)
    gateway_serial = GatewaySerial(dict(WORDS))
    gateway_factory = SerialFactory(gateway_serial)
    gateway_channel = _channel(
        path=f"/dev/fake-e2e-{uuid.uuid4().hex}",
        allowlist=(GatewayAllowInterval(1, 0x0480, 62),
                   GatewayAllowInterval(1, 0x0584, 6),
                   GatewayAllowInterval(1, 0x0604, 6)),
        serial_timeout_s=0.3)
    with running_gateway(tmp_path, channels={"inverter_1": gateway_channel},
                         serial_factories={"inverter_1": gateway_factory},
                         token_path=token) as gateway:
        assert len(gateway_factory.instances) == 0
        solarman = _solarman_device("solarman_dev")
        local = _rtu_device("local_rtu_dev")
        remote = replace(
            get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab"),
            id="remote_rtu_dev", name="Remote RTU", transport="remote_rtu",
            address="127.0.0.1", port=gateway["port"], gateway_channel="inverter_1",
            slave_id=1, token_file=str(token), use_tls=False,
            network_timeout_s=2.0, logger_serial=0,
            poll_interval=1.0, enabled=True, catalogue="sofar_hyd_g3",
            model="", firmware="", diagnostics_policy="disabled",
            identity_policy="provisional", inverter_serial="")
        local_fake_factory = WordMapFactory()
        local_transport = ModbusRtuTransport(
            local.address, slave_id=1, serial_timeout_s=0.1,
            serial_min_gap_ms=20.0, serial_factory=local_fake_factory)
        remote_transport = _client(gateway["port"], token,
                                   network_timeout_s=2.0)
        solarman_transport = SimpleWordTransport()
        databases = {
            "solarman": tmp_path / "eq-solarman.sqlite",
            "local": tmp_path / "eq-local.sqlite",
            "remote": tmp_path / "eq-remote.sqlite",
        }
        stores = {name: Store(path) for name, path in databases.items()}
        try:
            for name, device, transport in (
                    ("solarman", solarman, solarman_transport),
                    ("local", local, local_transport),
                    ("remote", remote, remote_transport)):
                acquire_cycle(device, transport, BASE_CATALOGUE, stores[name])
            words2 = dict(WORDS)
            words2[0x0485] = 1300
            solarman_transport.words = words2
            local_fake_factory.instances[0].words = words2
            gateway_serial.words = words2
            for name, device, transport in (
                    ("solarman", solarman, solarman_transport),
                    ("local", local, local_transport),
                    ("remote", remote, remote_transport)):
                acquire_cycle(device, transport, BASE_CATALOGUE, stores[name])
            base = datetime(2026, 2, 1, tzinfo=timezone.utc)
            _normalise_timestamps(databases["solarman"], [solarman.id], base)
            _normalise_timestamps(databases["local"], [local.id], base)
            _normalise_timestamps(databases["remote"], [remote.id], base)

            def rows(store, device_id):
                measurements = store.db.execute(
                    """SELECT name,raw_address,raw_words_json,value,unit,decoder_version,
                              semantic_status,catalogue_id,catalogue_version,
                              sign_status,validation_status
                       FROM measurements WHERE device_id=?
                       ORDER BY response_received_at,name""", (device_id,)).fetchall()
                blocks = store.db.execute(
                    """SELECT name,start_address,register_count,outcome,error,
                              raw_words_json,decode_outcome,storage_outcome
                       FROM blocks WHERE device_id=?
                       ORDER BY response_received_at,start_address""",
                    (device_id,)).fetchall()
                return measurements, blocks

            expected = rows(stores["solarman"], solarman.id)
            assert rows(stores["local"], local.id) == expected
            assert rows(stores["remote"], remote.id) == expected
            assert len(gateway_serial.writes) == 6  # 2 cycles * 3 essential blocks
        finally:
            remote_transport.disconnect()
            local_transport.disconnect()
            for store in stores.values():
                store.close()
        # Derived/calculated, historical energy and exports are identical.
        start = datetime(2026, 1, 31, tzinfo=timezone.utc).isoformat()
        end = datetime(2026, 2, 3, tzinfo=timezone.utc).isoformat()
        results = {}
        for name, device in (("solarman", solarman), ("local", local),
                             ("remote", remote)):
            queries = EvidenceQueries(databases[name])
            latest = queries.latest(device.id)
            energy = queries.energy(device.id, "inverter_active_power_total",
                                    start, end, 2.0)
            energy.pop("device_id", None)
            def strip_volatile(value):
                if isinstance(value, dict):
                    return {key: strip_volatile(item)
                            for key, item in value.items()
                            if key not in ("cycle_id", "response_received_at",
                                           "request_started_at", "observed_at")}
                if isinstance(value, list):
                    return [strip_volatile(item) for item in value]
                return value
            latest_derived = strip_volatile(latest["derived"])
            results[name] = (latest_derived, energy)
        assert results["local"] == results["solarman"]
        assert results["remote"] == results["solarman"]


def _write_service_config(tmp_path, gateway_port, token_path):
    config = tmp_path / "service-config.toml"
    config.write_text(f'''database = "{tmp_path / "service.sqlite"}"
catalogue = "{CATALOGUE_PATH}"

[[devices]]
id = "inverter_ari"
name = "ARI REMOTE"
catalogue = "sofar_hyd_g3"
poll_interval = 0.2
enabled = true
active_interface = "remote_rs485"
identity_policy = "provisional"
model = ""
firmware = ""

[[devices.interfaces]]
id = "logger"
name = "Alternative SOLARMAN"
transport = "solarman_v5"
enabled = true
address = "192.0.2.55"
port = 8899
logger_serial = 111
slave_id = 1

[[devices.interfaces]]
id = "remote_rs485"
name = "Remote RS485"
transport = "remote_rtu"
enabled = true
address = "127.0.0.1"
port = {gateway_port}
gateway_channel = "inverter_1"
slave_id = 1
use_tls = false
token_file = "{token_path}"
network_timeout_s = 2.0

[[devices]]
id = "inverter_labor"
name = "LABOR SOLARMAN"
catalogue = "sofar_hyd_g3"
poll_interval = 0.2
enabled = true
transport = "solarman_v5"
address = "192.0.2.56"
port = 8899
logger_serial = 222
slave_id = 1
model = ""
firmware = ""
''')
    return config


def _wait_until(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _http_json(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, json.loads(response.read().decode())


def test_end_to_end_service_with_actual_gateway_remote_client_viewer(tmp_path):
    token = _make_token(tmp_path)
    gateway_serial = GatewaySerial(dict(WORDS))
    gateway_factory = SerialFactory(gateway_serial)
    channel = _channel(
        path=f"/dev/fake-service-{uuid.uuid4().hex}",
        allowlist=(GatewayAllowInterval(1, 0x0480, 62),
                   GatewayAllowInterval(1, 0x0584, 6),
                   GatewayAllowInterval(1, 0x0604, 6)),
        serial_timeout_s=0.2)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": gateway_factory},
                         token_path=token) as gateway:
        time.sleep(0.15)
        assert len(gateway_serial.writes) == 0
        config_path = _write_service_config(tmp_path, gateway["port"], token)
        settings = load_settings(config_path)
        assert not settings.invalid_devices and len(settings.devices) == 2
        devices = {device.id: device for device in settings.devices}
        Store(settings.database).close()
        labor_state = {"fail": False}

        class LaborTransport(SimpleWordTransport):
            def read_holding_registers(self, address, count):
                if labor_state["fail"]:
                    raise __import__("ari_sofar.transport.errors",
                                     fromlist=["TransportTimeoutError"]).TransportTimeoutError(
                        "simulated Labor failure")
                return super().read_holding_registers(address, count)

        def factory(device):
            if device.transport == "remote_rtu":
                return RemoteRtuTransport(
                    device.address, port=device.port,
                    gateway_channel=device.gateway_channel,
                    slave_id=device.slave_id, token_file=device.token_file,
                    use_tls=device.use_tls, ca_file=device.ca_file,
                    network_timeout_s=device.network_timeout_s)
            return LaborTransport(dict(WORDS))

        app = create_app(settings, {device_id: BASE_CATALOGUE for device_id in devices},
                         settings.database, start_workers=True,
                         config_path=config_path, transport_factory=factory)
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
                result.update(runner=runner,
                              port=site._server.sockets[0].getsockname()[1])

            loop.run_until_complete(start())
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert ready.wait(10)
        url = f"http://127.0.0.1:{result['port']}"

        def success_blocks(device_id):
            try:
                with sqlite3.connect(settings.database) as db:
                    return db.execute(
                        "SELECT COUNT(*) FROM blocks WHERE device_id=? "
                        "AND outcome='success'", (device_id,)).fetchone()[0]
            except sqlite3.OperationalError:
                return 0

        def failure_blocks(device_id):
            try:
                with sqlite3.connect(settings.database) as db:
                    return db.execute(
                        "SELECT COUNT(*) FROM blocks WHERE device_id=? "
                        "AND outcome IN ('communication_error','connection_error')",
                        (device_id,)).fetchone()[0]
            except sqlite3.OperationalError:
                return 0

        try:
            assert _wait_until(lambda: success_blocks("inverter_ari") >= 3 and
                               success_blocks("inverter_labor") >= 3)
            assert _wait_until(lambda: len(gateway_serial.writes) >= 6)
            runtime = app[RUNTIME]
            assert set(runtime.workers) == {"inverter_ari", "inverter_labor"}
            status, listing = _http_json(f"{url}/api/v1/devices")
            assert status == 200
            items = {item["id"]: item for item in listing["devices"]}
            ari = items["inverter_ari"]
            assert ari["transport"] == "remote_rtu"
            assert ari["communication"]["state"] in (
                "successful_acquisition", "connecting", "configured")
            interfaces = {entry["id"]: entry for entry in ari["interfaces"]}
            assert interfaces["remote_rs485"]["selected"] is True
            assert interfaces["logger"]["status"] == "not_selected_not_polled"
            diagnostics = ari["transport_diagnostics"]
            assert diagnostics.get("last_gateway_session_id")
            assert diagnostics.get("last_network_rtt_ms") is not None
            assert diagnostics.get("last_serial_latency_ms") is not None
            code, latest = _http_json(
                f"{url}/api/v1/devices/inverter_ari/latest")
            assert code == 200 and latest["measurements"]
            code, raw = _http_json(
                f"{url}/api/v1/devices/inverter_ari/raw")
            assert code == 200 and raw["blocks"]
            with sqlite3.connect(settings.database) as db:
                assert db.execute("SELECT version FROM schema_info").fetchone()[0] == 9

            # Labor communication failure does not interrupt remote ARI worker.
            labor_state["fail"] = True
            assert _wait_until(lambda: failure_blocks("inverter_labor") > 0)
            before = success_blocks("inverter_ari")
            assert _wait_until(lambda: success_blocks("inverter_ari") > before)
            # No autonomous gateway traffic when client acquisition is paused.
            # Pause ARI through existing API and verify gateway writes stop.
            request = urllib.request.Request(
                f"{url}/api/v1/devices/inverter_ari/acquisition", method="PUT",
                data=json.dumps({"action": "pause"}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as response:
                assert response.status == 200
            assert _wait_until(lambda: _http_json(
                f"{url}/api/v1/devices/inverter_ari/acquisition")[1]["actual"] == "paused")
            frozen = len(gateway_serial.writes)
            time.sleep(0.4)
            assert len(gateway_serial.writes) == frozen
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            loop.run_until_complete(result["runner"].cleanup())
            loop.close()


def test_gateway_duplicate_cache_and_resource_cleanup_are_bounded(tmp_path):
    serial_factory = SerialFactory()
    channel = _channel(path=f"/dev/fake-resource-{uuid.uuid4().hex}")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory},
                         server_overrides={"duplicate_cache_max_entries": 4,
                                           "rate_limit_per_second": 1000.0,
                                           "rate_limit_burst": 1000}) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=2.0)
        try:
            latencies = []
            for _ in range(12):
                started = time.monotonic()
                assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
                latencies.append((time.monotonic() - started) * 1000.0)
            diagnostics = client.diagnostics()
            status, health, _ = _http_request(
                gateway["port"], "GET", "/v1/status", token=gateway["token"])
            assert status == 200
            assert health["registry"]["entries"] <= 4
            assert health["registry"]["evictions"] > 0
            assert diagnostics["successful_transactions"] == 12
            assert len(serial_factory.instances[0].writes) == 12
            assert max(latencies) < 500.0
            # Sequential requests on a warm loopback connection are bounded
            # and measured below; no autonomous polling occurred.
            time.sleep(0.1)
            assert len(serial_factory.instances[0].writes) == 12
        finally:
            client.disconnect()
