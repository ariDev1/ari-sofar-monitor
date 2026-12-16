"""Offline measurement, lifecycle and mixed-transport acceptance for RTU."""
from __future__ import annotations

import asyncio
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import threading
import time
import urllib.request
import uuid

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.derived import derived
from ari_sofar.storage import SCHEMA_VERSION, Store
from ari_sofar.transport.errors import TransportConnectionLostError, TransportTimeoutError
from ari_sofar.transport.modbus_rtu import (
    ModbusRtuTransport,
    crc16_modbus,
    reset_channel_timing_for_tests,
)
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME
from ari_sofar.web.queries import EvidenceQueries

from test_modbus_rtu import FakeSerial, FakeSerialFactory, frame, _transport

ROOT = Path(__file__).parents[1]
BASE_CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DC_BUS_CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
BASE_DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")

# Synthetic words exercising signed values, phase identities and capability
# masks; both transports replay this exact evidence.
WORDS = {
    0x0480: 0xFFFF, 0x0481: 0xFFFF, 0x0482: 0xFFFF, 0x0483: 0xFFFF,
    0x0484: 5001, 0x0485: 1234, 0x0487: 1300,
    0x048D: 2301, 0x048E: 512, 0x048F: 1180,
    0x0498: 2295, 0x0499: 505, 0x049A: 1160,
    0x04A3: 2308, 0x04A4: 498, 0x04A5: 1150,
    0x0584: 3801, 0x0585: 105, 0x0586: 399,
    0x0588: 3795, 0x0589: 101, 0x058A: 383,
    0x0604: 5120, 0x0605: 250, 0x0606: 128, 0x0607: 0xFFF6,
}


class WordMapSerial(FakeSerial):
    """Responds to FC03 requests from a word map; no physical serial access."""

    def __init__(self, words=None, **kwargs):
        super().__init__(**kwargs)
        self.words = dict(words or WORDS)
        self.requests = []

    def write(self, data):
        request = bytes(data)
        self.writes.append(request)
        self.write_times.append(time.monotonic())
        self.requests.append(request)
        if self.write_error is not None:
            raise self.write_error
        if request[:2] == bytes((1, 3)) and len(request) >= 8:
            address = int.from_bytes(request[2:4], "big")
            count = int.from_bytes(request[4:6], "big")
            words = [self.words.get(address + offset, 0) for offset in range(count)]
            body = bytes((1, 3, count * 2)) + b"".join(
                word.to_bytes(2, "big") for word in words)
            response = body + crc16_modbus(body).to_bytes(2, "little")
            self.rx.extend(response)
        return len(data)


class WordMapFactory:
    def __init__(self, words=None):
        self.words = words or WORDS
        self.instances = []

    def __call__(self, **kwargs):
        serial = WordMapSerial(self.words, **kwargs)
        self.instances.append(serial)
        return serial


class SimpleWordTransport:
    def __init__(self, words=None, *, fail=False):
        self.words = dict(words or WORDS)
        self.fail = fail
        self.calls = []

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if self.fail:
            raise TransportTimeoutError("simulated SOLARMAN timeout")
        return [self.words.get(address + offset, 0) for offset in range(count)]

    def disconnect(self):
        pass


def _rtu_device(device_id="rtu_equiv", address=None, **overrides):
    fields = dict(
        id=device_id, name="RTU SYNTHETIC", transport="modbus_rtu",
        address=address or f"/dev/fake-rtu-{uuid.uuid4().hex}",
        logger_serial=0, port=8899, slave_id=1,
        serial_baud=9600, serial_bytesize=8, serial_parity="N",
        serial_stopbits=1, serial_timeout_s=0.1, serial_min_gap_ms=20.0,
        poll_interval=1.0, enabled=True, catalogue="sofar_hyd_g3",
        model="", firmware="", diagnostics_policy="disabled")
    fields.update(overrides)
    return replace(BASE_DEVICE, **fields)


def _solarman_device(device_id="solarman_equiv", **overrides):
    fields = dict(
        id=device_id, name="SOLARMAN SYNTHETIC", transport="solarman_v5",
        address="192.0.2.10", logger_serial=12345, port=8899, slave_id=1,
        poll_interval=1.0, enabled=True, catalogue="sofar_hyd_g3",
        model="", firmware="", diagnostics_policy="disabled")
    fields.update(overrides)
    return replace(BASE_DEVICE, **fields)


@pytest.fixture(autouse=True)
def _clear_timing():
    reset_channel_timing_for_tests()
    yield
    reset_channel_timing_for_tests()


def _normalise_timestamps(database, device_ids, base):
    with sqlite3.connect(database) as db:
        for device_id in device_ids:
            cycles = [row[0] for row in db.execute(
                "SELECT cycle_id FROM cycles WHERE device_id=? ORDER BY started_at",
                (device_id,))]
            for index, cycle_id in enumerate(cycles):
                at = (base + timedelta(seconds=index * 2)).isoformat()
                db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                           (at, at, cycle_id))
                db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                           "WHERE cycle_id=?", (at, at, cycle_id))
                db.execute("UPDATE measurements SET request_started_at=?,response_received_at=? "
                           "WHERE cycle_id=?", (at, at, cycle_id))
        db.commit()


def test_equivalent_evidence_through_solarman_and_rtu_decodes_identically(tmp_path):
    solarman_device = _solarman_device()
    rtu_device = _rtu_device()
    solarman_db = tmp_path / "solarman.sqlite"
    rtu_db = tmp_path / "rtu.sqlite"
    solarman_store = Store(solarman_db)
    rtu_store = Store(rtu_db)
    try:
        solarman_transport = SimpleWordTransport()
        factory = WordMapFactory()
        rtu_transport = ModbusRtuTransport(
            rtu_device.address, slave_id=1, serial_timeout_s=0.1,
            serial_min_gap_ms=20.0, serial_factory=factory)
        try:
            acquire_cycle(solarman_device, solarman_transport, BASE_CATALOGUE,
                          solarman_store)
            acquire_cycle(rtu_device, rtu_transport, BASE_CATALOGUE, rtu_store)
            # Second cycle with a different reported total power.
            words2 = dict(WORDS)
            words2[0x0485] = 1300
            factory.instances[0].words = words2
            solarman_transport.words = words2
            acquire_cycle(solarman_device, solarman_transport, BASE_CATALOGUE,
                          solarman_store)
            acquire_cycle(rtu_device, rtu_transport, BASE_CATALOGUE, rtu_store)
        finally:
            rtu_transport.disconnect()
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        _normalise_timestamps(solarman_db, [solarman_device.id], base)
        _normalise_timestamps(rtu_db, [rtu_device.id], base)

        def measurements(store, device_id):
            return store.db.execute(
                """SELECT name,raw_address,raw_words_json,value,unit,decoder_version,
                          semantic_status,catalogue_id,catalogue_version,sign_status,
                          validation_status
                   FROM measurements WHERE device_id=? ORDER BY response_received_at,name""",
                (device_id,)).fetchall()

        assert measurements(solarman_store, solarman_device.id) == \
            measurements(rtu_store, rtu_device.id)

        def blocks(store, device_id):
            return store.db.execute(
                """SELECT name,start_address,register_count,outcome,error,raw_words_json,
                          decode_outcome,storage_outcome
                   FROM blocks WHERE device_id=? ORDER BY response_received_at,start_address""",
                (device_id,)).fetchall()

        assert blocks(solarman_store, solarman_device.id) == \
            blocks(rtu_store, rtu_device.id)

        # FC03 requests emitted by RTU are the same reviewed essential blocks.
        assert [(int.from_bytes(req[2:4], "big"), int.from_bytes(req[4:6], "big"))
                for req in factory.instances[0].requests[:3]] == [
                    (0x0480, 62), (0x0584, 6), (0x0604, 6)]
    finally:
        solarman_store.close()
        rtu_store.close()

    solarman_queries = EvidenceQueries(solarman_db)
    rtu_queries = EvidenceQueries(rtu_db)
    start = datetime(2025, 12, 31, tzinfo=timezone.utc).isoformat()
    end = datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat()
    channel = "inverter_active_power_total"
    solarman_energy = solarman_queries.energy(
        solarman_device.id, channel, start, end, 2.0)
    rtu_energy = rtu_queries.energy(rtu_device.id, channel, start, end, 2.0)
    for ignored in ("device_id",):
        solarman_energy.pop(ignored, None)
        rtu_energy.pop(ignored, None)
    assert solarman_energy == rtu_energy

    def strip_volatile(value):
        if isinstance(value, dict):
            return {key: strip_volatile(item) for key, item in value.items()
                    if key not in ("cycle_id", "response_received_at",
                                   "request_started_at", "observed_at")}
        if isinstance(value, list):
            return [strip_volatile(item) for item in value]
        return value

    solarman_latest = solarman_queries.latest(solarman_device.id)
    rtu_latest = rtu_queries.latest(rtu_device.id)
    assert strip_volatile(solarman_latest["derived"]) == \
        strip_volatile(rtu_latest["derived"])
    assert {
        (m["name"], m["value"], m["unit"], m["sign_status"],
         m["validation_status"], m["semantic_status"])
        for m in solarman_latest["measurements"]
    } == {
        (m["name"], m["value"], m["unit"], m["sign_status"],
         m["validation_status"], m["semantic_status"])
        for m in rtu_latest["measurements"]
    }

    # Exports preserve identical decoded values and raw words.
    def decoded_rows(database, device_id):
        with sqlite3.connect(database) as db:
            stream = io.StringIO()
            from ari_sofar.evidence_export import export_lines
            stream.writelines(export_lines(db, device_id, "decoded", "csv"))
            stream.seek(0)
            reader = csv.DictReader(stream)
            return [{k: row[k] for k in (
                "name", "register_address", "original_register_words", "value", "unit",
                "semantic_status", "validation_status", "sign_status",
                "catalogue_id", "catalogue_version", "decoder_version")}
                for row in reader]

    assert decoded_rows(solarman_db, solarman_device.id) == \
        decoded_rows(rtu_db, rtu_device.id)

    # Schema v9 has no per-sample transport provenance column; historical
    # evidence is not relabelled.
    with sqlite3.connect(rtu_db) as db:
        assert db.execute("SELECT version FROM schema_info").fetchone()[0] == 9
        columns = {row[1] for row in db.execute("PRAGMA table_info(blocks)")}
        assert "transport" not in columns
    assert SCHEMA_VERSION == 9


def test_reconnect_invalidates_cached_mask_and_reacquires_gate(tmp_path):
    device = replace(
        _rtu_device("rtu_mask", catalogue="sofar_hyd_g3_v05"),
        poll_interval=1.0, dc_bus_policy="adaptive", dc_bus_interval_s=0.001,
        dc_bus_margin_s=0.0, dc_bus_latency_factor=1.0,
        dc_bus_max_deferrals=1)

    class TrackingTransport:
        def __init__(self, index):
            self.index = index
            self.calls = []

        def read_holding_registers(self, address, count):
            self.calls.append((address, count))
            if self.index == 0 and (address, count) == (0x0480, 62) and \
                    sum(1 for a, _ in self.calls if a == 0x0480) > 1:
                raise TransportConnectionLostError("simulated USB disconnection")
            if (address, count) == (0x06C0, 4):
                # First session declares DC bus supported; second session
                # declares it unsupported, proving masks are reacquired.
                if self.index == 0:
                    return [0, 504, 1, 65535]
                return [0, 0, 0, 0]
            if (address, count) == (0x06CC, 1):
                return [6800]
            return [WORDS.get(address + offset, 0) for offset in range(count)]

        def disconnect(self):
            self.disconnected = True

    transports = []

    def factory(_device):
        transport = TrackingTransport(len(transports))
        transports.append(transport)
        return transport

    store = Store(tmp_path / "mask-reconnect.sqlite")
    try:
        run_worker(device, factory, DC_BUS_CATALOGUE, store, cycles=3)
    finally:
        store.close()
    # First session acquired mask and bus; after connection loss a new session
    # re-acquired the mask (because the cached mask was invalidated) and did not
    # request the gated DC bus after the new mask declared it unsupported.
    assert len(transports) >= 2
    assert (0x06C0, 4) in transports[0].calls
    assert transports[0].calls.count((0x06CC, 1)) >= 1
    assert transports[1].calls.count((0x06C0, 4)) == 1
    assert (0x06CC, 1) not in transports[1].calls


def test_persistent_symlink_path_reresolves_after_device_change(tmp_path):
    first_target = tmp_path / "ttyUSB0"
    second_target = tmp_path / "ttyUSB1"
    first_target.write_text("one")
    second_target.write_text("two")
    alias = tmp_path / "usb-FTDI_BY-ID-if00-port0"
    alias.symlink_to(first_target)
    first = ModbusRtuTransport(
        str(alias), serial_factory=FakeSerialFactory(FakeSerial()))
    assert first.diagnostics()["resolved_serial_path"] == str(first_target.resolve())
    first.disconnect()
    alias.unlink()
    alias.symlink_to(second_target)
    second = ModbusRtuTransport(
        str(alias), serial_factory=FakeSerialFactory(FakeSerial()))
    try:
        assert second.diagnostics()["resolved_serial_path"] == str(second_target.resolve())
    finally:
        second.disconnect()


def test_pseudo_terminal_fc03_transaction_without_physical_hardware():
    pytest.importorskip("serial")
    import os
    import select

    master_fd, slave_fd = os.openpty()
    slave_path = os.ttyname(slave_fd)
    response = bytes.fromhex("01 03 02 00 02 39 85")
    request_seen = []

    def responder():
        deadline = time.monotonic() + 5
        buffer = bytearray()
        while time.monotonic() < deadline and len(buffer) < 8:
            ready, _, _ = select.select([master_fd], [], [], 0.1)
            if ready:
                buffer.extend(os.read(master_fd, 64))
        request_seen.append(bytes(buffer[:8]))
        if len(buffer) >= 8:
            os.write(master_fd, response)

    thread = threading.Thread(target=responder, daemon=True)
    thread.start()
    transport = ModbusRtuTransport(
        slave_path, slave_id=1, serial_timeout_s=0.5, serial_min_gap_ms=20.0)
    try:
        assert transport.read_holding_registers(0x0404, 1) == [2]
        assert request_seen[0] == bytes.fromhex("01 03 04 04 00 01 C4 FB")
        diagnostics = transport.diagnostics()
        assert diagnostics["successful_transactions"] == 1
        assert diagnostics["tioclex_applied"] is True
        with pytest.raises(OSError):
            os.close(os.open(slave_path, os.O_RDWR | os.O_NOCTTY))
    finally:
        transport.disconnect()
        thread.join(2)
        os.close(master_fd)
        os.close(slave_fd)


def _http_json(url, method="GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"} if data is not None else {})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read().decode())


def _http_text(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read().decode()


def _wait_until(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_mixed_rtu_and_solarman_service_acceptance(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ari_sofar.transport.modbus_rtu._load_pyserial",
        lambda: (_ for _ in ()).throw(AssertionError("physical serial import")))
    database = tmp_path / "mixed.sqlite"
    rtu_device = _rtu_device("inverter_rtu", address="/dev/fake-mixed-rtu",
                             poll_interval=0.1)
    solarman_device = _solarman_device("inverter_labor", poll_interval=0.1)
    config = tmp_path / "config.toml"
    config.write_text("")
    Store(database).close()  # service startup initializes schema before workers
    settings = Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (rtu_device, solarman_device), retention_hours=None)
    state = {"fail_labor": False, "rtu_transports": 0, "solarman_transports": 0}
    calls = {"inverter_rtu": 0, "inverter_labor": 0}
    lock = threading.Lock()

    class CountingSolarman(SimpleWordTransport):
        def read_holding_registers(self, address, count):
            with lock:
                calls["inverter_labor"] += 1
            if state["fail_labor"]:
                raise TransportTimeoutError("simulated Labor communication failure")
            return super().read_holding_registers(address, count)

    def factory(device):
        if device.transport == "modbus_rtu":
            state["rtu_transports"] += 1
            return ModbusRtuTransport(
                device.address, slave_id=device.slave_id,
                serial_baud=device.serial_baud,
                serial_bytesize=device.serial_bytesize,
                serial_parity=device.serial_parity,
                serial_stopbits=device.serial_stopbits,
                serial_timeout_s=0.1,
                serial_min_gap_ms=device.serial_min_gap_ms,
                serial_factory=WordMapFactory())
        state["solarman_transports"] += 1
        return CountingSolarman()

    class CountingRtu:
        def __init__(self, inner):
            self.inner = inner

        def read_holding_registers(self, address, count):
            with lock:
                calls["inverter_rtu"] += 1
            return self.inner.read_holding_registers(address, count)

        def disconnect(self):
            return self.inner.disconnect()

    def counting_factory(device):
        transport = factory(device)
        return CountingRtu(transport) if device.transport == "modbus_rtu" else transport

    app = create_app(settings, {rtu_device.id: BASE_CATALOGUE,
                                solarman_device.id: BASE_CATALOGUE},
                     database, start_workers=True, config_path=config,
                     transport_factory=counting_factory)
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
            with sqlite3.connect(database) as db:
                return db.execute(
                    "SELECT COUNT(*) FROM blocks WHERE device_id=? AND outcome='success'",
                    (device_id,)).fetchone()[0]
        except sqlite3.OperationalError:
            return 0

    def failure_blocks(device_id):
        try:
            with sqlite3.connect(database) as db:
                return db.execute(
                    "SELECT COUNT(*) FROM blocks WHERE device_id=? "
                    "AND outcome IN ('communication_error','connection_error')",
                    (device_id,)).fetchone()[0]
        except sqlite3.OperationalError:
            return 0

    try:
        assert _wait_until(lambda: success_blocks("inverter_rtu") >= 3 and
                           success_blocks("inverter_labor") >= 3)
        runtime = app[RUNTIME]
        assert set(runtime.workers) == {"inverter_rtu", "inverter_labor"}
        assert len(runtime.workers) == 2

        # API identifies each device transport accurately.
        status, listing = _http_json(f"{url}/api/v1/devices")
        assert status == 200
        devices = {item["id"]: item for item in listing["devices"]}
        rtu_meta = devices["inverter_rtu"]
        assert rtu_meta["transport"] == "modbus_rtu"
        assert rtu_meta["port"] is None
        assert rtu_meta["transport_parameters"]["serial_baud"] == 9600
        assert rtu_meta["transport_parameters"]["serial_min_gap_ms"] == 20.0
        assert "current_configuration_only" in rtu_meta["transport_provenance"]
        solarman_meta = devices["inverter_labor"]
        assert solarman_meta["transport"] == "solarman_v5"
        assert solarman_meta["port"] == 8899
        assert solarman_meta["transport_parameters"]["port"] == 8899

        # Full and compact latest contracts, diagnostics, sample inspector,
        # raw and export endpoints remain compatible for the RTU device.
        for compact in (False, True):
            suffix = "?compact=1" if compact else ""
            code, latest = _http_json(
                f"{url}/api/v1/devices/inverter_rtu/latest{suffix}")
            assert code == 200 and latest["device_id"] == "inverter_rtu"
        code, diagnostics = _http_json(
            f"{url}/api/v1/devices/inverter_rtu/diagnostics")
        assert code == 200
        assert diagnostics["transport_parameters"]["transport"] == "modbus_rtu"
        assert diagnostics["transport_timing"]["configured_min_gap_ms"] == 20.0
        code, raw = _http_json(f"{url}/api/v1/devices/inverter_rtu/raw")
        assert code == 200 and raw["blocks"]
        measurement_id = raw["blocks"][0]["registers"][0].get("decoded_measurement_id")
        code, latest_full = _http_json(
            f"{url}/api/v1/devices/inverter_rtu/latest")
        assert latest_full["measurements"]
        mid = latest_full["measurements"][0]["measurement_id"]
        code, sample = _http_json(
            f"{url}/api/v1/devices/inverter_rtu/samples/{mid}")
        assert code == 200 and sample["measurement_id"] == mid
        code, exported = _http_text(
            f"{url}/api/v1/export?device=inverter_rtu&layer=decoded&format=csv")
        assert code == 200 and "value" in exported and "inverter_active_power" not in ""
        code, raw_export = _http_text(
            f"{url}/api/v1/export?device=inverter_rtu&layer=raw&format=jsonl")
        assert code == 200 and "raw_words" in raw_export
        # Schema remains v9.
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT version FROM schema_info").fetchone()[0] == 9

        # Pause only the RTU device; Labor continues independently.
        code, paused = _http_json(
            f"{url}/api/v1/devices/inverter_rtu/acquisition", "PUT",
            {"action": "pause"})
        assert code == 200
        assert _wait_until(lambda: _http_json(
            f"{url}/api/v1/devices/inverter_rtu/acquisition")[1]["actual"] == "paused")
        frozen_rtu = calls["inverter_rtu"]
        labor_before = success_blocks("inverter_labor")
        time.sleep(0.45)
        assert calls["inverter_rtu"] == frozen_rtu
        assert success_blocks("inverter_labor") > labor_before
        # Resume and verify the RTU worker acquires again.
        code, resumed = _http_json(
            f"{url}/api/v1/devices/inverter_rtu/acquisition", "PUT",
            {"action": "resume"})
        assert code == 200
        assert _wait_until(lambda: calls["inverter_rtu"] > frozen_rtu)

        # A communication failure on Labor does not stop the RTU device.
        state["fail_labor"] = True
        assert _wait_until(lambda: failure_blocks("inverter_labor") > 0)
        rtu_before = success_blocks("inverter_rtu")
        assert _wait_until(lambda: success_blocks("inverter_rtu") > rtu_before)
        assert state["rtu_transports"] >= 1
        assert state["solarman_transports"] >= 1
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()
    reset_channel_timing_for_tests(rtu_device.address)
