"""Offline native Modbus RTU transport tests (no physical serial hardware)."""
from __future__ import annotations

from collections import deque
import multiprocessing
import os
from pathlib import Path
import sys
import threading
import time
import uuid

import pytest

from ari_sofar.devices import load_settings
from ari_sofar.transport.channel import canonical_serial_path
from ari_sofar.transport.errors import (
    TransportCancelledError,
    TransportConfigurationError,
    TransportConnectionLostError,
    TransportDependencyError,
    TransportDeviceUnavailableError,
    TransportInvalidResponseError,
    TransportModbusExceptionError,
    TransportOwnershipError,
    TransportProtocolError,
    TransportSerialPermissionError,
    TransportTimeoutError,
)
from ari_sofar.transport.factory import (build_transport,
                                         supported_transport_ids,
                                         validate_transport)
from ari_sofar.transport.modbus_rtu import (
    ModbusRtuTransport,
    build_fc03_request,
    crc16_modbus,
    parse_fc03_response,
    reset_channel_timing_for_tests,
)


def frame(words, *, slave=1, function=3, byte_count=None):
    data = b"".join(int(word).to_bytes(2, "big") for word in words)
    count = len(data) if byte_count is None else byte_count
    body = bytes((slave, function, count)) + data
    return body + crc16_modbus(body).to_bytes(2, "little")


def exception_frame(code, *, slave=1, function=0x83):
    body = bytes((slave, function, code))
    return body + crc16_modbus(body).to_bytes(2, "little")


class FakeSerial:
    """Injected serial implementation; never opens a real device."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.port = kwargs.get("port")
        self.timeout = kwargs.get("timeout", 1.0)
        self.write_timeout = kwargs.get("write_timeout", 1.0)
        self.rx = bytearray()
        self.chunks = deque()
        self.response_queue = deque()
        self.writes = []
        self.write_times = []
        self.flush_count = 0
        self.close_count = 0
        self.closed = False
        self.read_error = None
        self.write_error = None
        self.flush_error = None
        self.close_delay = 0.0
        self.write_delay = 0.0
        self.initial_rx = b""

    @property
    def in_waiting(self):
        return len(self.rx) + sum(len(chunk) for chunk in self.chunks)

    def queue(self, *items):
        self.response_queue.extend(items)

    def write(self, data):
        self.writes.append(bytes(data))
        self.write_times.append(time.monotonic())
        if self.write_delay:
            time.sleep(self.write_delay)
        if self.write_error is not None:
            raise self.write_error
        if self.response_queue:
            item = self.response_queue.popleft()
            if isinstance(item, list):
                self.chunks.extend(item)
            elif item:
                self.rx.extend(item)
        return len(data)

    def flush(self):
        self.flush_count += 1
        if self.flush_error is not None:
            raise self.flush_error

    def read(self, size):
        if self.read_error is not None:
            raise self.read_error
        if self.chunks:
            chunk = self.chunks.popleft()
            if len(chunk) > size:
                self.chunks.appendleft(chunk[size:])
                chunk = chunk[:size]
            return chunk
        if not self.rx:
            return b""
        take = min(size, len(self.rx))
        result = bytes(self.rx[:take])
        del self.rx[:take]
        return result

    def close(self):
        if self.close_delay:
            time.sleep(self.close_delay)
        self.close_count += 1
        self.closed = True

    def cancel_read(self):
        pass


class FakeSerialFactory:
    def __init__(self, serial=None, *, initial_rx=b"", error=None, **attrs):
        self.serial = serial
        self.instances = []
        self.initial_rx = initial_rx
        self.error = error
        self.attrs = attrs

    def __call__(self, **kwargs):
        if self.error is not None:
            raise self.error
        serial = self.serial if self.serial is not None else FakeSerial(**kwargs)
        if self.serial is not None:
            serial.kwargs.update(kwargs)
        if self.serial is None:
            serial.initial_rx = self.initial_rx
            if self.initial_rx:
                serial.rx.extend(self.initial_rx)
            for key, value in self.attrs.items():
                setattr(serial, key, value)
        self.instances.append(serial)
        return serial


@pytest.fixture(autouse=True)
def _timing_isolation():
    reset_channel_timing_for_tests()
    yield
    reset_channel_timing_for_tests()


def _path():
    return f"/dev/fake-rtu-{uuid.uuid4().hex}"


def _transport(serial, path=None, **kwargs):
    path = path or _path()
    kwargs.setdefault("serial_timeout_s", 0.05)
    return ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(serial), **kwargs)


# ---- frame, CRC and parser ------------------------------------------------
def test_verified_golden_fc03_transaction():
    request = build_fc03_request(0x0404, 1, 1)
    assert request == bytes.fromhex("01 03 04 04 00 01 C4 FB")
    response = bytes.fromhex("01 03 02 00 02 39 85")
    assert parse_fc03_response(response, slave_id=1, quantity=1) == [0x0002]
    fake = FakeSerial()
    transport = _transport(fake)
    try:
        fake.queue(response)
        assert transport.read_holding_registers(0x0404, 1) == [0x0002]
        assert fake.writes == [request]
        assert fake.kwargs["baudrate"] == 9600
        assert fake.kwargs["bytesize"] == 8
        assert fake.kwargs["parity"] == "N"
        assert fake.kwargs["stopbits"] == 1
        assert fake.kwargs["timeout"] == 0.05
        assert fake.kwargs["write_timeout"] == 0.05
        assert fake.kwargs["xonxoff"] is False
        assert fake.kwargs["rtscts"] is False
        assert fake.kwargs["dsrdtr"] is False
        assert fake.kwargs["exclusive"] is True
    finally:
        transport.disconnect()


def test_crc16_modbus_standard_vectors():
    assert crc16_modbus(bytes.fromhex("01 03 04 04 00 01")) == 0xFBC4
    assert crc16_modbus(bytes.fromhex("01 03 02 00 02")) == 0x8539


@pytest.mark.parametrize("words", [
    [0x0002],
    [1, 2, 3, 4, 5, 6],
    list(range(1, 63)),
    list(range(125)),
])
def test_response_lengths_up_to_125_registers(words):
    raw = frame(words)
    assert parse_fc03_response(raw, slave_id=1, quantity=len(words)) == words


def test_signed_raw_register_words_are_preserved_unchanged():
    words = [0xFFFF, 0x8000, 0x7FFF, 0x0000]
    parsed = parse_fc03_response(frame(words), slave_id=1, quantity=4)
    assert parsed == [0xFFFF, 0x8000, 0x7FFF, 0x0000]


def test_parse_rejects_crc_slave_function_byte_count_truncation_and_trailing():
    good = frame([2])
    bad_crc = good[:-1] + bytes((good[-1] ^ 0xFF,))
    with pytest.raises(TransportProtocolError, match="CRC"):
        parse_fc03_response(bad_crc, slave_id=1, quantity=1)
    with pytest.raises(TransportProtocolError, match="unexpected slave"):
        parse_fc03_response(frame([2], slave=2), slave_id=1, quantity=1)
    with pytest.raises(TransportProtocolError, match="unexpected function"):
        parse_fc03_response(frame([2], function=4), slave_id=1, quantity=1)
    with pytest.raises(TransportInvalidResponseError, match="byte count"):
        parse_fc03_response(frame([2, 3]), slave_id=1, quantity=1)
    with pytest.raises(TransportInvalidResponseError, match="truncated|incomplete"):
        parse_fc03_response(good[:-1], slave_id=1, quantity=1)
    with pytest.raises(TransportInvalidResponseError, match="trailing"):
        parse_fc03_response(good + frame([3]), slave_id=1, quantity=1)
    with pytest.raises(TransportInvalidResponseError):
        parse_fc03_response(b"\x01", slave_id=1, quantity=1)


def test_valid_modbus_exception_response_preserves_code_and_raw_bytes():
    raw = exception_frame(0x02)
    with pytest.raises(TransportModbusExceptionError) as error:
        parse_fc03_response(raw, slave_id=1, quantity=1)
    assert error.value.exception_code == 2
    assert error.value.raw_bytes == raw
    assert "illegal data address" in str(error.value)


@pytest.mark.parametrize("address,quantity", [
    (-1, 1), (65536, 1), (1, 0), (1, 126), (0xFFFF, 2), (True, 1),
])
def test_request_builder_rejects_invalid_address_or_quantity(address, quantity):
    with pytest.raises(TransportConfigurationError):
        build_fc03_request(address, quantity, 1)


def test_broadcast_slave_zero_is_rejected():
    with pytest.raises(TransportConfigurationError, match="broadcast"):
        build_fc03_request(0x0404, 1, 0)
    with pytest.raises(TransportConfigurationError):
        parse_fc03_response(frame([1], slave=0), slave_id=0, quantity=1)


# ---- transport receive behaviour -----------------------------------------
def test_fragmented_receive_is_reassembled_without_changing_words():
    fake = FakeSerial()
    response = frame([0x1234, 0xFFFF])
    fake.queue([response[:1], response[1:3], response[3:5], response[5:]])
    transport = _transport(fake)
    try:
        assert transport.read_holding_registers(0x0480, 2) == [0x1234, 0xFFFF]
        assert len(fake.writes) == 1
    finally:
        transport.disconnect()


@pytest.mark.parametrize("case,error_type", [
    ("no_response", TransportTimeoutError),
    ("partial", TransportInvalidResponseError),
    ("wrong_slave", TransportProtocolError),
    ("wrong_function", TransportProtocolError),
    ("bad_byte_count", TransportInvalidResponseError),
    ("bad_crc", TransportProtocolError),
    ("trailing", TransportInvalidResponseError),
    ("multiple_frames", TransportInvalidResponseError),
])
def test_failed_transactions_preserve_raw_bytes_and_do_not_retry(case, error_type):
    fake = FakeSerial()
    good = frame([2])
    if case == "no_response":
        fake.queue(None)
    elif case == "partial":
        fake.queue(good[:4])
    elif case == "wrong_slave":
        fake.queue(frame([2], slave=2))
    elif case == "wrong_function":
        fake.queue(frame([2], function=4))
    elif case == "bad_byte_count":
        raw = frame([2], byte_count=4)
        fake.queue(raw)
    elif case == "bad_crc":
        fake.queue(good[:-1] + bytes((good[-1] ^ 0xFF,)))
    elif case == "trailing":
        fake.queue(good + b"\xAA")
    else:
        fake.queue(good + good)
    transport = _transport(fake, serial_timeout_s=0.03)
    try:
        with pytest.raises(error_type) as error:
            transport.read_holding_registers(0x0404, 1)
        assert len(fake.writes) == 1  # no automatic retry
        raw = getattr(error.value, "raw_bytes", None)
        assert raw is not None
        assert transport.diagnostics()["last_error"]
        if case != "no_response":
            assert raw
    finally:
        transport.disconnect()


def test_modbus_exception_is_reported_and_session_can_continue():
    fake = FakeSerial()
    fake.queue(exception_frame(0x03), frame([7]))
    transport = _transport(fake)
    try:
        with pytest.raises(TransportModbusExceptionError) as error:
            transport.read_holding_registers(0x0404, 1)
        assert error.value.exception_code == 3
        assert error.value.raw_bytes == exception_frame(0x03)
        assert transport.diagnostics()["modbus_exceptions"] == 1
        assert not transport.diagnostics()["quarantined"]
        assert transport.read_holding_registers(0x0404, 1) == [7]
    finally:
        transport.disconnect()


def test_timeout_quarantines_session_and_blocks_ambiguous_late_response():
    path = _path()
    fake = FakeSerial()
    fake.queue(None, frame([2]))
    transport = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(fake), serial_timeout_s=0.02)
    started = time.monotonic()
    try:
        with pytest.raises(TransportTimeoutError):
            transport.read_holding_registers(0x0404, 1)
        assert time.monotonic() - started < 0.4
        assert fake.writes and len(fake.writes) == 1
        diagnostics = transport.diagnostics()
        assert diagnostics["timeouts"] == 1
        assert diagnostics["quarantined"] is True
        assert diagnostics["recovery_events"] >= 1
        # A delayed response with matching byte count is never accepted as a
        # later request on the quarantined session.
        late = frame([2])
        fake.rx.extend(late)
        with pytest.raises(TransportConnectionLostError, match="quarantined"):
            transport.read_holding_registers(0x0404, 1)
        assert len(fake.writes) == 1
    finally:
        transport.disconnect()


def test_new_session_rejects_pending_stale_bytes_before_transmitting():
    path = _path()
    stale = frame([0x0002])
    factory = FakeSerialFactory(initial_rx=stale)
    transport = ModbusRtuTransport(
        path, serial_factory=factory, serial_timeout_s=0.05)
    try:
        with pytest.raises(TransportProtocolError, match="late bytes|unsolicited") as error:
            transport.read_holding_registers(0x0404, 1)
        serial = factory.instances[0]
        assert serial.writes == []
        assert error.value.raw_bytes == stale
        assert transport.diagnostics()["quarantined"] is True
    finally:
        transport.disconnect()


def test_failure_recovery_timing_precedes_new_session_transaction():
    path = _path()
    first_fake = FakeSerial()
    first_fake.queue(None)
    first = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(first_fake), serial_timeout_s=0.02)
    try:
        with pytest.raises(TransportTimeoutError):
            first.read_holding_registers(0x0404, 1)
        failure_completed = time.monotonic()
    finally:
        first.disconnect()
    second_fake = FakeSerial()
    second_fake.queue(frame([2]))
    second = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(second_fake), serial_timeout_s=0.05)
    try:
        assert second.read_holding_registers(0x0404, 1) == [2]
        assert second_fake.write_times[0] - failure_completed >= 0.09
    finally:
        second.disconnect()


# ---- timing ---------------------------------------------------------------
def test_minimum_20ms_host_gap_is_enforced_and_recorded():
    fake = FakeSerial()
    fake.queue(frame([1]), frame([2]))
    transport = _transport(fake, serial_min_gap_ms=20.0)
    try:
        assert transport.read_holding_registers(0x0404, 1) == [1]
        assert transport.read_holding_registers(0x0404, 1) == [2]
        assert fake.write_times[1] - fake.write_times[0] >= 0.019
        diagnostics = transport.diagnostics()
        assert diagnostics["configured_min_gap_ms"] == 20.0
        assert diagnostics["effective_min_gap_ms"] >= 20.0
        assert diagnostics["last_host_observed_gap_ms"] >= 19.0
        assert diagnostics["timing_basis"] == "host_observed_monotonic"
    finally:
        transport.disconnect()


def test_configured_50ms_gap_is_enforced():
    fake = FakeSerial()
    fake.queue(frame([1]), frame([2]))
    transport = _transport(fake, serial_min_gap_ms=50.0)
    try:
        transport.read_holding_registers(0x0404, 1)
        transport.read_holding_registers(0x0404, 1)
        assert fake.write_times[1] - fake.write_times[0] >= 0.048
        assert transport.diagnostics()["last_host_observed_gap_ms"] >= 48.0
    finally:
        transport.disconnect()


def test_effective_gap_respects_rtu_frame_separation_at_low_baud():
    fake = FakeSerial()
    transport = _transport(fake, serial_baud=300, serial_min_gap_ms=20.0)
    try:
        diagnostics = transport.diagnostics()
        # 3.5 character times at 300 8N1 is ~116.7 ms, greater than 20 ms.
        assert diagnostics["required_frame_gap_ms"] > 100.0
        assert diagnostics["effective_min_gap_ms"] > 100.0
    finally:
        transport.disconnect()


@pytest.mark.parametrize("gap", [0, 5, 19.999, -20])
def test_invalid_shorter_gap_is_rejected_for_sofar_profile(gap):
    with pytest.raises(TransportConfigurationError, match="20"):
        ModbusRtuTransport(_path(), serial_min_gap_ms=gap,
                           serial_factory=FakeSerialFactory(FakeSerial()))


def test_overlapping_requests_are_rejected():
    fake = FakeSerial()
    fake.queue(None)
    transport = _transport(fake, serial_timeout_s=0.15)
    errors = []

    def first():
        try:
            transport.read_holding_registers(0x0404, 1)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=first)
    thread.start()
    time.sleep(0.03)
    try:
        with pytest.raises(TransportOwnershipError, match="Overlapping"):
            transport.read_holding_registers(0x0404, 1)
    finally:
        thread.join(2)
        transport.disconnect()
    assert errors and isinstance(errors[0], TransportTimeoutError)


def test_bounded_write_times_out_without_indefinite_blocking():
    fake = FakeSerial()
    fake.write_delay = 0.5
    transport = _transport(fake, serial_timeout_s=0.03)
    started = time.monotonic()
    try:
        with pytest.raises(TransportTimeoutError, match="write"):
            transport.read_holding_registers(0x0404, 1)
        assert time.monotonic() - started < 0.25
        assert transport.diagnostics()["quarantined"] is True
    finally:
        transport.disconnect()


def test_bounded_shutdown_with_slow_close():
    fake = FakeSerial()
    fake.close_delay = 0.5
    transport = _transport(fake, serial_timeout_s=0.03)
    started = time.monotonic()
    transport.disconnect()
    assert time.monotonic() - started < 0.25
    transport.disconnect()  # idempotent


# ---- ownership ------------------------------------------------------------
def test_in_process_ownership_conflict_and_clean_release():
    path = _path()
    first = ModbusRtuTransport(path, serial_factory=FakeSerialFactory(FakeSerial()))
    try:
        with pytest.raises(TransportOwnershipError):
            ModbusRtuTransport(path, serial_factory=FakeSerialFactory(FakeSerial()))
    finally:
        first.disconnect()
    second = ModbusRtuTransport(path, serial_factory=FakeSerialFactory(FakeSerial()))
    second.disconnect()


def test_symlink_alias_uses_same_canonical_channel(tmp_path):
    real = tmp_path / "ttyUSB7"
    real.write_text("synthetic device marker")
    alias = tmp_path / "by-id-alias"
    alias.symlink_to(real)
    assert canonical_serial_path(str(alias)) == canonical_serial_path(str(real))
    first = ModbusRtuTransport(str(real),
                               serial_factory=FakeSerialFactory(FakeSerial()))
    try:
        with pytest.raises(TransportOwnershipError):
            ModbusRtuTransport(str(alias),
                               serial_factory=FakeSerialFactory(FakeSerial()))
    finally:
        first.disconnect()


def test_constructor_open_failure_releases_ownership():
    path = _path()
    with pytest.raises(TransportSerialPermissionError):
        ModbusRtuTransport(
            path, serial_factory=FakeSerialFactory(error=PermissionError("denied")))
    # The lock must have been released after failed construction.
    transport = ModbusRtuTransport(path, serial_factory=FakeSerialFactory(FakeSerial()))
    transport.disconnect()


def _hold_rtu_lock(path, ready, release):
    transport = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(FakeSerial()), open_now=False)
    ready.set()
    try:
        release.wait(5)
    finally:
        transport.disconnect()


def test_cross_process_ownership_conflict_and_release():
    context = multiprocessing.get_context("fork")
    path = _path()
    ready = context.Event()
    release = context.Event()
    process = context.Process(target=_hold_rtu_lock, args=(path, ready, release))
    process.start()
    try:
        assert ready.wait(3)
        with pytest.raises(TransportOwnershipError, match="another local process"):
            ModbusRtuTransport(
                path, serial_factory=FakeSerialFactory(FakeSerial()), open_now=False)
    finally:
        release.set()
        process.join(5)
    transport = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(FakeSerial()), open_now=False)
    transport.disconnect()


def test_cancellation_during_serial_operation_is_bounded_and_releases_ownership():
    path = _path()
    cancel = threading.Event()
    fake = FakeSerial()
    fake.queue(None)
    transport = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(fake), serial_timeout_s=1.0,
        cancel_event=cancel)
    errors = []

    def run():
        try:
            transport.read_holding_registers(0x0404, 1)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.03)
    started = time.monotonic()
    transport.cancel()
    thread.join(2)
    assert not thread.is_alive()
    assert time.monotonic() - started < 0.4
    assert errors and isinstance(errors[0], TransportCancelledError)
    assert len(fake.writes) == 1
    transport.disconnect()
    replacement = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(FakeSerial()), open_now=False)
    replacement.disconnect()


# ---- connection errors ----------------------------------------------------
def test_serial_open_errors_are_mapped_to_distinct_categories():
    with pytest.raises(TransportDeviceUnavailableError):
        ModbusRtuTransport(
            _path(), serial_factory=FakeSerialFactory(error=FileNotFoundError(
                "No such file or directory")))
    with pytest.raises(TransportSerialPermissionError):
        ModbusRtuTransport(
            _path(), serial_factory=FakeSerialFactory(error=PermissionError(
                "Permission denied")))
    conflict = OSError(11, "Could not exclusively lock port: Resource temporarily unavailable")
    with pytest.raises(TransportOwnershipError):
        ModbusRtuTransport(_path(), serial_factory=FakeSerialFactory(error=conflict))


def test_serial_disconnection_maps_to_connection_lost_and_reconnects():
    path = _path()
    fake = FakeSerial()
    fake.queue(frame([1]))
    transport = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(fake), serial_timeout_s=0.05)
    try:
        assert transport.read_holding_registers(0x0404, 1) == [1]
        fake.read_error = OSError(5, "Input/output error")
        with pytest.raises(TransportConnectionLostError):
            transport.read_holding_registers(0x0404, 1)
        assert transport.diagnostics()["connection_lost"] == 1
    finally:
        transport.disconnect()
    replacement_fake = FakeSerial()
    replacement_fake.queue(frame([2]))
    replacement = ModbusRtuTransport(
        path, serial_factory=FakeSerialFactory(replacement_fake),
        serial_timeout_s=0.05)
    try:
        assert replacement.read_holding_registers(0x0404, 1) == [2]
    finally:
        replacement.disconnect()


def test_missing_optional_dependency_is_actionable(monkeypatch):
    monkeypatch.setitem(sys.modules, "serial", None)
    with pytest.raises(TransportDependencyError, match=r"\.\[rtu\]") as error:
        ModbusRtuTransport(_path())
    assert "pyserial" in str(error.value)


def test_importing_application_does_not_require_pyserial():
    code = (
        "import sys; sys.modules['serial'] = None; "
        "import ari_sofar.cli, ari_sofar.web.application; "
        "from ari_sofar.transport.factory import supported_transport_ids; "
        "assert 'modbus_rtu' in supported_transport_ids(); "
        "import ari_sofar.transport.modbus_rtu"
    )
    import subprocess
    result = subprocess.run([sys.executable, "-c", code],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


# ---- configuration --------------------------------------------------------
def _config(tmp_path, devices):
    config = tmp_path / "config.toml"
    config.write_text(
        f'database = "{tmp_path / "evidence.sqlite"}"\n'
        f'catalogue = "{Path(__file__).parents[1] / "registers/sofar_hyd_g3.toml"}"\n\n'
        + "\n\n".join(devices) + "\n")
    return config


def _rtu_block(**overrides):
    fields = {
        "id": "inverter_rtu",
        "name": "RTU installation",
        "transport": "modbus_rtu",
        "address": "/dev/serial/by-id/usb-FTDI_SYNTHETIC-if00-port0",
        "slave_id": 1,
        "serial_baud": 9600,
        "serial_bytesize": 8,
        "serial_parity": "N",
        "serial_stopbits": 1,
        "serial_timeout_s": 1.0,
        "serial_min_gap_ms": 20.0,
        "poll_interval": 1.0,
        "enabled": True,
        "catalogue": "sofar_hyd_g3",
    }
    fields.update(overrides)
    lines = ["[[devices]]"]
    for key, value in fields.items():
        if value is None:
            continue
        rendered = f'"{value}"' if isinstance(value, str) else str(value).lower() \
            if isinstance(value, bool) else str(value)
        lines.append(f"{key} = {rendered}")
    return "\n".join(lines)


def _solarman_block(**overrides):
    fields = {
        "id": "inverter_lab",
        "name": "Laboratory",
        "logger_serial": 0,
        "transport": "solarman_v5",
        "address": "192.0.2.10",
        "port": 8899,
        "slave_id": 1,
        "poll_interval": 1.0,
        "enabled": True,
        "catalogue": "sofar_hyd_g3",
    }
    fields.update(overrides)
    lines = ["[[devices]]"]
    for key, value in fields.items():
        if value is None:
            continue
        rendered = f'"{value}"' if isinstance(value, str) else str(value).lower() \
            if isinstance(value, bool) else str(value)
        lines.append(f"{key} = {rendered}")
    return "\n".join(lines)


def test_supported_transports_include_native_rtu_and_keep_tcp_unavailable():
    assert supported_transport_ids() == ("solarman_v5", "modbus_rtu", "remote_rtu")
    from types import SimpleNamespace
    fake_tcp = SimpleNamespace(
        id="tcp", transport="modbus_tcp", address="192.0.2.1",
        port=502, logger_serial=0, slave_id=1)
    with pytest.raises(TransportConfigurationError, match="unsupported transport"):
        validate_transport(fake_tcp)


def test_valid_rtu_and_mixed_configuration_loads_without_hardware_access(
        tmp_path, monkeypatch):
    config = _config(tmp_path, [_rtu_block(), _solarman_block()])
    # Static validation must never touch pyserial/hardware.
    monkeypatch.setattr(
        "ari_sofar.transport.modbus_rtu._load_pyserial",
        lambda: (_ for _ in ()).throw(AssertionError("hardware import during validation")))
    settings = load_settings(config)
    assert not settings.invalid_devices
    assert {device.transport for device in settings.devices} == {
        "modbus_rtu", "solarman_v5"}
    rtu = next(device for device in settings.devices if device.transport == "modbus_rtu")
    assert rtu.serial_baud == 9600 and rtu.serial_min_gap_ms == 20.0
    assert rtu.slave_id == 1


def test_disabled_rtu_device_does_not_require_adapter_access(tmp_path):
    config = _config(tmp_path, [_rtu_block(
        id="disabled_rtu", enabled=False, address="/dev/does-not-exist-rtu")])
    settings = load_settings(config)
    assert not settings.invalid_devices
    assert settings.devices[0].enabled is False


@pytest.mark.parametrize("overrides,phrase", [
    ({"slave_id": 0}, "slave_id"),
    ({"slave_id": 248}, "slave_id"),
    ({"slave_id": True}, "slave_id"),
    ({"serial_timeout_s": 0}, "serial_timeout_s"),
    ({"serial_timeout_s": -1}, "serial_timeout_s"),
    ({"serial_timeout_s": "nan"}, "serial_timeout_s"),
    ({"serial_bytesize": 9}, "serial_bytesize"),
    ({"serial_parity": "X"}, "serial_parity"),
    ({"serial_stopbits": 3}, "serial_stopbits"),
    ({"serial_baud": 0}, "serial_baud"),
    ({"serial_min_gap_ms": 19.9}, "20"),
    ({"address": "192.0.2.1"}, "serial device path"),
    ({"address": "SET_LOCALLY"}, "serial device path"),
    ({"logger_serial": 123}, "SOLARMAN-only"),
    ({"port": 502}, "SOLARMAN-only"),
    ({"serial_rtscts": True}, "flow control"),
    ({"serial_xonxoff": True}, "flow control"),
])
def test_invalid_rtu_configuration_is_rejected_with_clear_diagnostic(
        tmp_path, overrides, phrase):
    config = _config(tmp_path, [_rtu_block(**overrides)])
    settings = load_settings(config)
    assert settings.devices == ()
    assert settings.invalid_devices
    assert phrase in settings.invalid_devices[0][1]


def test_unsupported_transport_in_configuration_is_rejected(tmp_path):
    config = _config(tmp_path, [_solarman_block(
        id="tcp", transport="modbus_tcp", address="192.0.2.20")])
    settings = load_settings(config)
    assert settings.devices == ()
    assert "unsupported transport" in settings.invalid_devices[0][1]


def test_duplicate_rtu_aliases_are_rejected_as_same_physical_channel(tmp_path):
    real = tmp_path / "ttyUSB0"
    real.write_text("marker")
    alias = tmp_path / "by-id-alias"
    alias.symlink_to(real)
    config = _config(tmp_path, [
        _rtu_block(id="rtu_a", address=str(real)),
        _rtu_block(id="rtu_b", address=str(alias)),
    ])
    settings = load_settings(config)
    assert settings.devices == ()
    assert len(settings.invalid_devices) == 2
    assert all("Duplicate physical communication channel" in reason
               for _, reason in settings.invalid_devices)


def test_build_rtu_transport_uses_registry_configuration(monkeypatch):
    from ari_sofar.transport import modbus_rtu
    captured = {}

    class Constructed:
        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

    monkeypatch.setattr(modbus_rtu, "ModbusRtuTransport", Constructed)
    from types import SimpleNamespace
    device = SimpleNamespace(
        id="rtu", transport="modbus_rtu", address="/dev/serial/by-id/x",
        slave_id=1, logger_serial=0, port=8899,
        serial_baud=9600, serial_bytesize=8, serial_parity="N",
        serial_stopbits=1, serial_timeout_s=1.0, serial_min_gap_ms=20.0,
        serial_xonxoff=False, serial_rtscts=False, serial_dsrdtr=False)
    # The registry checks isinstance(RegisterTransport); capture through a
    # direct builder validation instead.
    validate_transport(device)
    from ari_sofar.transport.factory import _build_rtu
    built = _build_rtu(device, 5.0)
    assert isinstance(built, Constructed)
    assert captured["args"] == ("/dev/serial/by-id/x",)
    assert captured["kwargs"]["slave_id"] == 1
    assert captured["kwargs"]["serial_baud"] == 9600
    assert captured["kwargs"]["serial_min_gap_ms"] == 20.0


def test_blocking_read_is_bounded_by_response_timeout():
    class BlockingReadSerial(FakeSerial):
        def read(self, size):
            time.sleep(0.5)
            return b""

    fake = BlockingReadSerial()
    transport = _transport(fake, serial_timeout_s=0.03)
    started = time.monotonic()
    try:
        with pytest.raises(TransportTimeoutError):
            transport.read_holding_registers(0x0404, 1)
        assert time.monotonic() - started < 0.25
        assert transport.diagnostics()["quarantined"] is True
    finally:
        transport.disconnect()
