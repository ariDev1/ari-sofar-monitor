"""Focused synthetic tests for optional read-only Emonio EMS acquisition.

All tests use in-memory fake clients or an isolated loopback fake TCP server.
No physical Emonio, production service, configuration or database is touched.
"""
from __future__ import annotations

import asyncio
import gc
import json
import socket
import struct
import threading
import time
import tracemalloc
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.ems_controller.config import (
    ApiConfig, ControllerConfigError, EmonioMeasurementConfig,
    load_controller_config,
)
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.emonio import (
    EMONIO_BLOCKS, EMONIO_REGISTER_MAP_ID, EMONIO_MEASUREMENT_CONTRACT,
    EmonioDecodeError, EmonioMeasurementService, EmonioModbusClient,
    EmonioModbusException, EmonioProtocolError, build_read_request,
    decode_cdab_float, decode_measurement_block, parse_read_response,
    validate_measurements,
)
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerViewConfig,
    register_ems_controller_routes,
)
from ari_sofar.web.keys import RUNTIME
from test_ems_controller import FakeClock, ReadOnlyFakeTransport, _write_config

ROOT = Path(__file__).parents[1]


def _word_pair(value: float) -> tuple[int, int]:
    high, low = struct.unpack(">HH", struct.pack(">f", value))
    return low, high


def _block_words(**values) -> list[int]:
    defaults = {
        "vrms": 230.0, "irms": 10.0, "p": 0.0, "q": 0.0,
        "s": 2300.0, "frequency": 50.0, "energy": 1.0, "pf": 0.0,
    }
    defaults.update(values)
    words = [0] * 16
    offsets = {
        "vrms": 0, "irms": 2, "p": 4, "q": 6, "s": 8,
        "frequency": 10, "energy": 12, "pf": 14,
    }
    for field, offset in offsets.items():
        low, high = _word_pair(defaults[field])
        words[offset] = low
        words[offset + 1] = high
    return words


def _synthetic_blocks():
    return {
        "A": _block_words(
            vrms=229.5, irms=11.25, p=-123.5, q=456.25, s=500.0,
            frequency=50.01, energy=12.5, pf=-0.25),
        "B": _block_words(
            vrms=230.125, irms=9.75, p=50.25, q=-20.5, s=500.0,
            frequency=49.99, energy=-3.25, pf=0.75),
        "C": _block_words(
            vrms=228.875, irms=8.5, p=-0.25, q=0.5, s=10.0,
            frequency=49.98, energy=0.0, pf=0.0),
        "TOTAL": _block_words(
            vrms=229.5, irms=29.5, p=-73.5, q=436.25, s=1010.0,
            frequency=50.0, energy=9.25, pf=-0.07),
    }


def _emonio_config(**overrides) -> EmonioMeasurementConfig:
    values = dict(
        enabled=True,
        id="emonio_test_pcc",
        address="127.0.0.1",
        port=502,
        unit_id=1,
        poll_interval_s=0.5,
        timeout_s=0.25,
        max_age_s=2.0,
        reconnect_backoff_s=(0.05, 0.1),
        register_map=EMONIO_REGISTER_MAP_ID,
        firmware_version="3.0.80-release",
        measurement_point="pcc",
        phase_mapping="A=L1,B=L2,C=L3",
        sign_convention="meter_native",
    )
    values.update(overrides)
    return EmonioMeasurementConfig(**values)


class FakeEmonioClient:
    """Read-only client double; no register-write method exists."""

    def __init__(self, blocks=None):
        self.blocks = dict(blocks or _synthetic_blocks())
        self.calls = []
        self.closed = 0
        self.connections_opened = 1
        self.fail_with = None
        self.fail_block = None
        self.fail_remaining = 0
        self.block_event = None
        self.entered = threading.Event()
        self.release = threading.Event()

    def read_measurement_block(self, start_register, quantity=16):
        self.calls.append((start_register, quantity))
        if self.block_event is not None:
            self.entered.set()
            self.block_event.wait(5.0)
        if self.fail_with is not None and self.fail_remaining > 0:
            self.fail_remaining -= 1
            raise self.fail_with
        phase = dict(EMONIO_BLOCKS_BY_BASE)[start_register]
        if self.fail_block == phase:
            raise socket.timeout("synthetic timeout")
        return tuple(self.blocks[phase])

    def close(self):
        self.closed += 1


EMONIO_BLOCKS_BY_BASE = {base: name for name, base in EMONIO_BLOCKS}


def _service(config=None, client=None, clock=None, events=None):
    clock = clock or FakeClock()
    client = client or FakeEmonioClient()
    events = events if events is not None else []

    def emit(event, severity, details):
        events.append((event, severity, dict(details)))

    service = EmonioMeasurementService(
        config or _emonio_config(), emit=emit, clock=clock.monotonic,
        wall_clock=clock.wall, client_factory=lambda _cfg: client)
    return service, client, clock, events


def _write_measurement_config(path: Path, *,
                              extra: str = "", enabled: bool = True) -> Path:
    path.write_text(path.read_text(encoding="utf-8") + f'''
[measurement.emonio]
enabled = {"true" if enabled else "false"}
id = "emonio_test_pcc"
address = "127.0.0.1"
port = 502
unit_id = 1
poll_interval_s = 0.5
timeout_s = 0.25
max_age_s = 2.0
reconnect_backoff_s = [0.05, 0.1]
register_map = "{EMONIO_REGISTER_MAP_ID}"
firmware_version = "3.0.80-release"
measurement_point = "pcc"
phase_mapping = "A=L1,B=L2,C=L3"
sign_convention = "meter_native"
{extra}''', encoding="utf-8")
    return path


def _controller_with_emonio(tmp_path, client_factory):
    path = _write_measurement_config(_write_config(tmp_path))
    config = load_controller_config(path)
    clock = FakeClock()
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        clock=clock.monotonic, wall_clock=clock.wall,
        emonio_client_factory=client_factory)
    return controller, clock


def test_config_compatibility_example_and_validation(tmp_path):
    # Existing controller configs without [measurement.emonio] remain valid.
    existing_dir = tmp_path / "existing"
    existing_dir.mkdir()
    existing = load_controller_config(_write_config(existing_dir))
    assert existing.measurement_emonio is None
    assert existing.public_dict()["measurement"]["emonio"] is None

    example = load_controller_config(ROOT / "config.ems-controller.example.toml")
    assert example.measurement_emonio is not None
    assert example.measurement_emonio.enabled is False
    assert example.measurement_emonio.register_map == EMONIO_REGISTER_MAP_ID
    assert example.public_dict()["measurement"]["emonio"]["read_only"] is True
    assert example.public_dict()["measurement"]["emonio"]["write_capability"] is False

    # Labor config without Emonio stays compatible.
    labor = tmp_path / "labor"
    labor.mkdir()
    labor_path = _write_config(labor)
    labor_path.write_text(labor_path.read_text().replace(
        'device_id = "inverter_home"', 'device_id = "inverter_lab"'))
    labor_config = load_controller_config(labor_path)
    assert labor_config.device_id == "inverter_lab"
    assert labor_config.measurement_emonio is None

    enabled_dir = tmp_path / "enabled"
    enabled_dir.mkdir()
    enabled_path = _write_measurement_config(_write_config(enabled_dir))
    assert enabled_path.is_file()
    loaded = load_controller_config(enabled_path)
    assert loaded.measurement_emonio.enabled is True
    assert loaded.measurement_emonio.id == "emonio_test_pcc"
    assert loaded.measurement_emonio.port == 502
    assert loaded.measurement_emonio.unit_id == 1
    assert loaded.measurement_emonio.timeout_s == 0.25
    assert loaded.measurement_emonio.max_age_s == 2.0

    # Validate required fields/bounds/unknown fields/sign rule/register map.
    base = _write_config(enabled_dir).read_text()
    cases = [
        ("[measurement.emonio]\nenabled = true\n", "address is required"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\nport = 0\n",
         "port"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\nunit_id = 256\n",
         "unit_id"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "poll_interval_s = 0.1\n", "poll_interval_s"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "poll_interval_s = 1.0\ntimeout_s = 2.0\n", "timeout_s"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "poll_interval_s = 2.0\nmax_age_s = 1.0\n", "max_age_s"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "reconnect_backoff_s = []\n", "reconnect_backoff_s"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "sign_convention = 'invert_all'\n", "sign_convention"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "register_map = 'unknown'\n", "register_map"),
        ("[measurement.emonio]\nenabled = true\naddress = 'x'\n"
         "unknown = true\n", "unsupported field"),
        ("[measurement]\nother = true\n", "unsupported field"),
        ("[measurement]\n", "measurement.emonio"),
    ]
    for text, match in cases:
        bad = tmp_path / f"bad-{abs(hash(text))}.toml"
        bad.write_text(base + "\n" + text)
        with pytest.raises(ControllerConfigError, match=match):
            load_controller_config(bad)


def test_cli_check_validates_enabled_measurement_without_network(tmp_path, capsys):
    from ari_sofar.ems_controller.cli import main
    _write_measurement_config(_write_config(tmp_path))
    state_dir = tmp_path / "state"
    assert not state_dir.exists()
    assert main(["--config", str(tmp_path / "controller.toml"), "--check"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["configuration"] == "valid"
    assert payload["measurement"]["emonio"]["enabled"] is True
    assert not state_dir.exists()


def test_protocol_decode_signed_values_raw_words_and_validation():
    request = build_read_request(7, 1, 100, 16)
    assert request == struct.pack(">HHHBBHH", 7, 0, 6, 1, 0x03, 100, 16)
    with pytest.raises(ValueError):
        build_read_request(0, 1, 0, 0)
    with pytest.raises(ValueError):
        build_read_request(0, 1, 0xFFFF, 2)

    low, high = _word_pair(-123.5)
    assert decode_cdab_float(low, high) == pytest.approx(-123.5)
    words = _block_words(
        vrms=229.5, irms=11.25, p=-123.5, q=456.25, s=500.0,
        frequency=50.01, energy=12.5, pf=-0.25)
    decoded = decode_measurement_block(words)
    assert decoded["p"] == pytest.approx(-123.5)
    assert decoded["q"] == pytest.approx(456.25)
    assert decoded["pf"] == pytest.approx(-0.25)

    # Short/non-finite/non-Count blocks fail explicitly.
    with pytest.raises(EmonioDecodeError):
        decode_measurement_block(words[:-1])
    nan_words = list(words)
    nan_low, nan_high = _word_pair(float("nan"))
    nan_words[4], nan_words[5] = nan_low, nan_high
    with pytest.raises(EmonioDecodeError):
        decode_measurement_block(nan_words)

    # Valid complete response round-trip, including negative P/Q.
    tx, unit = 9, 2
    payload = struct.pack(">BB", 0x03, 32) + struct.pack(">16H", *words)
    response = struct.pack(">HHHB", tx, 0, len(payload) + 1, unit) + payload
    parsed = parse_read_response(
        response, transaction_id=tx, unit_id=unit, quantity=16)
    assert list(parsed) == words
    for bad, error in (
        (response[:-1], EmonioProtocolError),
        (struct.pack(">HHHB", tx + 1, 0, len(payload) + 1, unit) + payload,
         EmonioProtocolError),
        (struct.pack(">HHHB", tx, 1, len(payload) + 1, unit) + payload,
         EmonioProtocolError),
        (struct.pack(">HHHB", tx, 0, len(payload) + 1, unit + 1) + payload,
         EmonioProtocolError),
        (struct.pack(">HHHB", tx, 0, 3, unit) + bytes((0x83, 0x02)),
         EmonioModbusException),
    ):
        with pytest.raises(error):
            parse_read_response(
                bad, transaction_id=tx, unit_id=unit, quantity=16)

    blocks = {}
    for name, block_words in _synthetic_blocks().items():
        blocks[name] = decode_measurement_block(block_words)
    quality, warnings, derived = validate_measurements(blocks)
    assert quality == "VALID" and warnings == ()
    assert derived["sum_p"] == pytest.approx(
        blocks["A"]["p"] + blocks["B"]["p"] + blocks["C"]["p"])
    assert derived["delta_p"] == pytest.approx(
        blocks["TOTAL"]["p"] - derived["sum_p"])
    assert derived["sum_q"] == pytest.approx(
        blocks["A"]["q"] + blocks["B"]["q"] + blocks["C"]["q"])
    degraded = {phase: dict(values) for phase, values in blocks.items()}
    degraded["A"]["vrms"] = -1.0
    degraded["B"]["pf"] = 1.5
    quality2, warnings2, _ = validate_measurements(degraded)
    assert quality2 == "DEGRADED"
    assert "A_VRMS_NEGATIVE" in warnings2
    assert "B_PF_OUT_OF_RANGE" in warnings2
    # Signed active/reactive values remain untouched by validation.
    assert degraded["A"]["p"] == blocks["A"]["p"]


def test_snapshot_preserves_identity_signed_values_raw_and_timestamps():
    service, client, clock, events = _service()
    assert service.snapshot()["state"] == "STARTING"
    assert service.run_cycle() is True
    snapshot = service.snapshot()
    assert snapshot["contract"] == EMONIO_MEASUREMENT_CONTRACT
    assert snapshot["service"] == "ari-sofar-ems-controller"
    assert snapshot["read_only"] is True
    assert snapshot["physical_write_capability"] is False
    assert snapshot["configured"] is True
    assert snapshot["enabled"] is True
    assert snapshot["state"] == "ONLINE"
    assert snapshot["fresh"] is True
    assert snapshot["stale"] is False
    assert snapshot["sample_age_s"] == 0.0
    assert snapshot["worker_running"] is False

    assigned = snapshot["assigned_device"]
    assert assigned["id"] == "emonio_test_pcc"
    assert assigned["measurement_point"] == "pcc"
    assert assigned["phase_mapping"] == "A=L1,B=L2,C=L3"
    assert assigned["sign_convention"] == "meter_native"
    assert assigned["firmware_version"] == "3.0.80-release"
    comm = snapshot["communication"]
    assert comm["register_map"] == EMONIO_REGISTER_MAP_ID
    assert comm["word_order"] == "CDAB"
    assert comm["block_bases"] == {"A": 0, "B": 100, "C": 200, "TOTAL": 300}
    assert comm["read_only"] is True

    sample = snapshot["latest_sample"]
    assert sample["identity"]["device_id"] == "emonio_test_pcc"
    assert sample["identity"]["acquisition_owner"] == "ari-sofar-ems-controller"
    assert sample["quality"] == "VALID"
    assert sample["warnings"] == []
    assert sample["started_at"] and sample["completed_at"]
    assert sample["completed_monotonic_ns"] >= sample["started_monotonic_ns"]
    assert sample["phases"]["A"]["p"] == pytest.approx(-123.5)
    assert sample["phases"]["A"]["q"] == pytest.approx(456.25)
    assert sample["phases"]["B"]["p"] == pytest.approx(50.25)
    assert sample["total"]["p"] == pytest.approx(-73.5)
    assert sample["total"]["q"] == pytest.approx(436.25)
    assert sample["phases"]["A"]["raw_words"] == _synthetic_blocks()["A"]
    assert sample["total"]["raw_words"] == _synthetic_blocks()["TOTAL"]
    assert len(sample["phases"]["A"]["raw_words"]) == 16
    assert sample["phases"]["A"]["acquired_at"]
    assert sample["phases"]["A"]["request_started_at"]
    assert sample["derived"]["delta_q"] == pytest.approx(0.0, abs=1e-4)
    assert client.calls == [(0, 16), (100, 16), (200, 16), (300, 16)]
    assert [row[0] for row in events] == ["emonio_measurement_online"]
    assert service.snapshot()["latest_sample"]["cycle_id"] == 1


def test_stale_detection_timeout_failure_and_recovery_without_fabrication():
    clock = FakeClock()
    events = []
    client = FakeEmonioClient()
    service, client, clock, events = _service(
        client=client, clock=clock, events=events)
    assert service.run_cycle() is True
    first = service.snapshot()
    assert first["state"] == "ONLINE" and first["fresh"] is True
    first_completed = first["latest_sample"]["completed_at"]

    # No network I/O occurs during snapshot; age is computed honestly.
    calls_before = len(client.calls)
    clock.advance(2.1)
    stale = service.snapshot()
    assert len(client.calls) == calls_before
    assert stale["state"] == "STALE"
    assert stale["fresh"] is False
    assert stale["stale"] is True
    assert stale["stale_reason"] == "max_age_exceeded"
    assert stale["sample_age_s"] == pytest.approx(2.1)
    assert stale["latest_sample"]["completed_at"] == first_completed

    # Timeout marks offline, preserves the old sample as stale and is explicit.
    client.fail_with = socket.timeout("synthetic timeout")
    client.fail_remaining = 1
    assert service.run_cycle() is False
    failed = service.snapshot()
    assert failed["state"] == "OFFLINE"
    assert failed["fresh"] is False
    assert failed["stale"] is True
    assert failed["stale_reason"] == "communication_failed"
    assert failed["latest_sample"]["completed_at"] == first_completed
    acq = failed["acquisition"]
    assert acq["failed_cycles"] == 1
    assert acq["timeouts"] == 1
    assert acq["consecutive_failures"] == 1
    assert acq["last_failure"]["kind"] == "TIMEOUT"
    assert acq["last_failure"]["block"] == "A"
    assert acq["last_attempt_outcome"] == "failed"

    # Recovery reconnects, verifies a fresh cycle and emits transition events.
    clock.advance(0.5)
    assert service.run_cycle() is True
    recovered = service.snapshot()
    assert recovered["state"] == "ONLINE"
    assert recovered["fresh"] is True
    assert recovered["stale"] is False
    assert recovered["acquisition"]["valid_cycles"] == 2
    assert recovered["acquisition"]["failed_cycles"] == 1
    assert recovered["acquisition"]["reconnects"] == 1
    assert recovered["acquisition"]["consecutive_failures"] == 0
    assert recovered["acquisition"]["last_recovery_at"]
    assert recovered["acquisition"]["last_failure"]["kind"] == "TIMEOUT"
    names = [row[0] for row in events]
    assert names == [
        "emonio_measurement_online", "emonio_measurement_failed",
        "emonio_measurement_recovered",
    ]
    assert client.closed >= 1


def test_degraded_measurement_and_protocol_exception_are_explicit():
    clock = FakeClock()
    blocks = _synthetic_blocks()
    blocks["A"] = _block_words(vrms=-230.0, p=-10.0, q=5.0, s=100.0, pf=2.0)
    client = FakeEmonioClient(blocks)
    service, client, clock, events = _service(client=client, clock=clock)
    assert service.run_cycle() is True
    degraded = service.snapshot()
    assert degraded["state"] == "DEGRADED"
    assert degraded["fresh"] is True
    assert degraded["latest_sample"]["quality"] == "DEGRADED"
    assert "A_VRMS_NEGATIVE" in degraded["latest_sample"]["warnings"]
    assert "A_PF_OUT_OF_RANGE" in degraded["latest_sample"]["warnings"]
    assert degraded["latest_sample"]["phases"]["A"]["p"] == pytest.approx(-10.0)

    client.fail_with = EmonioModbusException(2)
    client.fail_remaining = 1
    assert service.run_cycle() is False
    failed = service.snapshot()
    assert failed["state"] == "OFFLINE"
    assert failed["fresh"] is False
    assert failed["latest_sample"]["cycle_id"] == 1
    assert failed["acquisition"]["modbus_exceptions"] == 1
    assert failed["acquisition"]["last_failure"]["kind"] == "MODBUS_EXCEPTION"
    assert failed["acquisition"]["last_failure"]["exception_code"] == 2


class _LoopbackEmonioServer:
    def __init__(self, blocks, *, close_after_responses=None):
        self.blocks = blocks
        self.requests = []
        self.close_after_responses = close_after_responses
        self._stop = threading.Event()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self._server.settimeout(0.2)
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(
            target=self._serve, name="fake-emonio-server", daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    @staticmethod
    def _recv_exact(conn, size):
        data = bytearray()
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk:
                raise ConnectionError("closed")
            data.extend(chunk)
        return bytes(data)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn.settimeout(0.5)
            connection_responses = 0
            try:
                while not self._stop.is_set():
                    header = self._recv_exact(conn, 7)
                    tx, protocol, length, unit = struct.unpack(">HHHB", header)
                    body = self._recv_exact(conn, length - 1)
                    function = body[0]
                    start = int.from_bytes(body[1:3], "big")
                    quantity = int.from_bytes(body[3:5], "big")
                    self.requests.append((function, start, quantity,
                                          protocol, unit))
                    if function != 0x03 or protocol != 0 or length != 6:
                        return
                    phase = EMONIO_BLOCKS_BY_BASE[start]
                    words = self.blocks[phase]
                    pdu = bytes((0x03, len(words) * 2)) + struct.pack(
                        ">" + "H" * len(words), *words)
                    conn.sendall(
                        struct.pack(">HHHB", tx, 0, len(pdu) + 1, unit) + pdu)
                    connection_responses += 1
                    if self.close_after_responses is not None and \
                            connection_responses >= self.close_after_responses:
                        break
            except (OSError, ConnectionError, KeyError):
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass


def test_loopback_read_only_fc03_acquisition_and_worker_lifecycle():
    blocks = _synthetic_blocks()
    server = _LoopbackEmonioServer(blocks).start()
    clock = FakeClock()
    client = EmonioModbusClient(_emonio_config(port=server.port))
    service = EmonioMeasurementService(
        _emonio_config(port=server.port, poll_interval_s=0.25,
                       timeout_s=0.2, max_age_s=1.0),
        clock=time.monotonic, client_factory=lambda _cfg: client)
    try:
        assert service.start() is True
        assert service.start() is True  # idempotent: still one worker thread
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            snap = service.snapshot()
            if snap["fresh"] and snap["latest_sample"]:
                break
            time.sleep(0.02)
        snap = service.snapshot()
        assert snap["fresh"] is True
        assert snap["state"] == "ONLINE"
        assert snap["worker_running"] is True
        assert len([t for t in threading.enumerate()
                    if t.name == service.WORKER_NAME]) == 1
        sample = snap["latest_sample"]
        assert sample["phases"]["A"]["p"] == pytest.approx(-123.5)
        assert sample["phases"]["B"]["q"] == pytest.approx(-20.5)
        assert sample["total"]["p"] == pytest.approx(-73.5)
        assert sample["phases"]["A"]["raw_words"] == blocks["A"]
        assert server.requests
        assert all(item[0] == 0x03 for item in server.requests)
        assert {item[1] for item in server.requests} == {0, 100, 200, 300}
        assert all(item[2] == 16 for item in server.requests)
        assert all(item[3] == 0 and item[4] == 1
                   for item in server.requests)
    finally:
        service.close()
        server.stop()
    assert not service.worker_alive
    assert not any(t.name == service.WORKER_NAME
                   for t in threading.enumerate())
    assert service.snapshot()["state"] == "STOPPED"


def test_loopback_client_reconnects_after_peer_disconnect():
    blocks = _synthetic_blocks()
    server = _LoopbackEmonioServer(blocks, close_after_responses=4).start()
    client = EmonioModbusClient(_emonio_config(
        port=server.port, poll_interval_s=0.25, timeout_s=0.2,
        max_age_s=1.0, reconnect_backoff_s=(0.05, 0.1)))
    service = EmonioMeasurementService(
        _emonio_config(
            port=server.port, poll_interval_s=0.25, timeout_s=0.2,
            max_age_s=1.0, reconnect_backoff_s=(0.05, 0.1)),
        clock=time.monotonic, client_factory=lambda _cfg: client)
    try:
        assert service.start() is True
        deadline = time.monotonic() + 5.0
        snapshot = service.snapshot()
        while time.monotonic() < deadline:
            snapshot = service.snapshot()
            if snapshot["fresh"] and \
                    snapshot["acquisition"]["connections_opened"] >= 2 and \
                    snapshot["acquisition"]["failed_cycles"] >= 1:
                break
            time.sleep(0.02)
        assert snapshot["fresh"] is True
        assert snapshot["state"] == "ONLINE"
        assert snapshot["acquisition"]["connections_opened"] >= 2
        assert snapshot["acquisition"]["failed_cycles"] >= 1
        assert snapshot["acquisition"]["reconnects"] >= 1
        assert len(server.requests) >= 8
        assert all(item[0] == 0x03 for item in server.requests)
    finally:
        service.close()
        server.stop()
    assert not service.worker_alive


def test_failure_isolation_controller_api_and_viewer_proxy(tmp_path):
    blocking = FakeEmonioClient()
    blocking.block_event = threading.Event()
    controller, clock = _controller_with_emonio(
        tmp_path, lambda _cfg: blocking)
    token_file = tmp_path / "api.token"
    token_file.write_text("viewer-status-token")
    token_file.chmod(0o600)
    api = StatusApi(
        ApiConfig(enabled=True, bind_address="127.0.0.1", port=0,
                  token_file=str(token_file)),
        controller).start()
    base = f"http://127.0.0.1:{api.port}"
    try:
        baseline = controller.run_cycle()
        assert baseline["overall_status"] == "matches"
        assert baseline["blockers"] == []
        clock.advance(1.0)
        assert controller.emonio_measurement.start() is True
        assert blocking.entered.wait(2.0)
        # While the Emonio worker is blocked in socket I/O, controller cycle,
        # status API and measurement snapshot remain responsive and unchanged.
        started = time.monotonic()
        report = controller.run_cycle()
        assert time.monotonic() - started < 1.0
        assert report["overall_status"] == "matches"
        assert report["blockers"] == []
        req = urllib.request.Request(
            base + "/v1/measurements/emonio",
            headers={"Authorization": "Bearer viewer-status-token"})
        started = time.monotonic()
        with urllib.request.urlopen(req, timeout=2) as response:
            payload = json.loads(response.read())
        assert time.monotonic() - started < 1.0
        assert payload["contract"] == EMONIO_MEASUREMENT_CONTRACT
        assert payload["state"] in ("STARTING", "OFFLINE", "STALE")
        assert payload["fresh"] is False
        assert payload["worker_running"] is True

        # Unauthenticated GET is rejected; old snapshot remains absent.
        try:
            urllib.request.urlopen(base + "/v1/measurements/emonio", timeout=2)
            raise AssertionError("expected HTTP 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        blocking.block_event.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            snap = controller.emonio_measurement_payload()
            if snap["fresh"]:
                break
            time.sleep(0.02)
        assert controller.emonio_measurement_payload()["fresh"] is True

        # Viewer backend proxy route and measurement wrapper.
        proxy = EmsControllerProxy(EmsControllerViewConfig(
            enabled=True, address="127.0.0.1", port=api.port,
            status_token_file=str(token_file)))
        assert proxy.emonio_measurement_payload()["online"] is True
        runtime = SimpleNamespace(ems_controller_proxy=proxy)
        app = web.Application()
        app[RUNTIME] = runtime
        register_ems_controller_routes(app)

        async def run():
            async with TestClient(TestServer(app)) as client:
                response = await client.get(
                    "/api/v1/ems-controller/measurements/emonio")
                assert response.status == 200
                data = await response.json()
                assert data["contract"] == "ems_controller_viewer_v1"
                assert data["online"] is True
                assert data["measurement"]["contract"] == \
                    EMONIO_MEASUREMENT_CONTRACT
                assert data["measurement"]["fresh"] is True
                assert data["read_only"] is True
                alias = await client.get(
                    "/api/v1/ems-controller/measurement/emonio")
                assert alias.status == 200

        asyncio.run(run())
        # Controller still reports matching/healthy Fixed Passive state.
        assert controller.run_cycle()["overall_status"] == "matches"
        assert controller.configuration_payload()["desired"]["mode"] == 3
        assert controller.configuration_payload()["desired"]["blo_w"] == 100
    finally:
        blocking.block_event.set()
        api.stop()
        controller.close()


def test_run_forever_starts_and_close_stops_optional_worker(tmp_path):
    client = FakeEmonioClient()
    controller, clock = _controller_with_emonio(
        tmp_path, lambda _cfg: client)
    try:
        controller.run_forever(max_cycles=1)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            snap = controller.emonio_measurement_payload()
            if snap["fresh"]:
                break
            time.sleep(0.02)
        snap = controller.emonio_measurement_payload()
        assert snap["fresh"] is True
        assert snap["worker_running"] is True
        assert snap["latest_sample"]["quality"] == "VALID"
        assert controller.run_cycle()["overall_status"] == "matches"
    finally:
        controller.close()
    assert controller.emonio_measurement_payload()["worker_running"] is False
    assert controller.emonio_measurement_payload()["state"] == "STOPPED"


def test_disabled_configuration_and_bounded_resources(tmp_path):
    # Disabled/absent config never starts a worker or opens a socket.
    disabled_path = _write_measurement_config(
        _write_config(tmp_path), enabled=False)
    disabled = load_controller_config(disabled_path)
    disabled_client = FakeEmonioClient()
    service = EmonioMeasurementService(
        disabled.measurement_emonio,
        client_factory=lambda _cfg: disabled_client)
    assert service.start() is False
    assert service.snapshot()["state"] == "DISABLED"
    assert service.snapshot()["fresh"] is False
    assert service.snapshot()["stale_reason"] == "disabled_by_configuration"
    assert service.run_cycle() is False
    assert disabled_client.calls == []
    service.close()
    disabled_proxy = EmsControllerProxy(EmsControllerViewConfig(enabled=False))
    offline_measurement = disabled_proxy.emonio_measurement_payload()
    assert offline_measurement["configured"] is False
    assert offline_measurement["online"] is False
    assert offline_measurement["measurement"] is None
    assert offline_measurement["read_only"] is True

    # Bounded snapshot size, no accumulating sample history and transition-only
    # events across many successful/failed cycles.
    events = []
    client = FakeEmonioClient()
    service, client, clock, events = _service(events=events)
    for _ in range(50):
        assert service.run_cycle() is True
    gc.collect()
    tracemalloc.start()
    for _ in range(250):
        assert service.run_cycle() is True
    gc.collect()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert current < 1_000_000
    assert peak < 4_000_000
    snap = service.snapshot()
    encoded = json.dumps(snap)
    assert len(encoded) < 20_000
    assert "history" not in snap
    assert len(snap["latest_sample"]["phases"]["A"]["raw_words"]) == 16
    assert len(snap["latest_sample"]["total"]["raw_words"]) == 16
    assert snap["acquisition"]["successful_cycles"] == 300
    assert [row[0] for row in events] == ["emonio_measurement_online"]

    failing = FakeEmonioClient()
    failing.fail_with = socket.timeout("bounded")
    failing.fail_remaining = 10_000
    fservice, failing, fclock, fevents = _service(
        client=failing, clock=FakeClock(), events=[])
    for _ in range(100):
        assert fservice.run_cycle() is False
    fsnap = fservice.snapshot()
    assert fsnap["acquisition"]["failed_cycles"] == 100
    assert fsnap["acquisition"]["timeouts"] == 100
    assert [row[0] for row in fevents] == ["emonio_measurement_failed"]
    assert len(json.dumps(fsnap)) < 20_000
    fservice.close()
    service.close()
