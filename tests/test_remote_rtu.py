"""Offline tests for the dedicated ARI RS485 gateway and remote_rtu client."""
from __future__ import annotations

from contextlib import contextmanager
import asyncio
import http.client
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import threading
import time
import uuid

from aiohttp import web
import pytest

from ari_sofar.gateway.config import (GatewayChannelConfig,
                                      GatewayConfigurationError,
                                      GatewayServerConfig, GatewayConfig,
                                      GatewayAllowInterval,
                                      load_gateway_config)
from ari_sofar.gateway.protocol import PROTOCOL_VERSION, READ_ENDPOINT, STATUS_ENDPOINT
from ari_sofar.gateway.server import (create_gateway_app,
                                      load_gateway_token)
from ari_sofar.transport.errors import (
    TransportAuthenticationError,
    TransportConfigurationError,
    TransportConnectionLostError,
    TransportGatewayBusyError,
    TransportGatewayUnavailableError,
    TransportInvalidResponseError,
    TransportModbusExceptionError,
    TransportNetworkTimeoutError,
    TransportProtocolError,
    TransportTimeoutError,
    TransportTlsError,
)
from ari_sofar.transport.modbus_rtu import ModbusRtuTransport, reset_channel_timing_for_tests
from ari_sofar.transport.remote_rtu import RemoteRtuTransport

from test_modbus_rtu import (FakeSerial, exception_frame, frame)

ROOT = Path(__file__).parents[1]
WORDS = {0x0404: 2, 0x0405: 1, 0x0406: 3, 0x0407: 4,
         0x0480: 0xFFFF, 0x0481: 0xFFFF, 0x0482: 0xFFFF, 0x0483: 0xFFFF}


class GatewaySerial(FakeSerial):
    def __init__(self, words=None, *, mode="normal", **kwargs):
        super().__init__(**kwargs)
        self.words = dict(words or WORDS)
        self.mode = mode
        self.request_events = []

    def write(self, data):
        request = bytes(data)
        self.writes.append(request)
        self.write_times.append(time.monotonic())
        self.request_events.append(("write", time.monotonic()))
        if self.write_delay:
            time.sleep(self.write_delay)
        if self.write_error is not None:
            raise self.write_error
        if self.mode == "silent":
            return len(data)
        if len(request) >= 8 and request[1] == 0x03:
            address = int.from_bytes(request[2:4], "big")
            quantity = int.from_bytes(request[4:6], "big")
            if self.mode == "malformed":
                bad = frame([1, 2, 3, 4])
                self.rx.extend(bad[:-1] + bytes((bad[-1] ^ 0xFF,)))
            elif self.mode == "truncated":
                self.rx.extend(frame([2])[:4])
            elif self.mode == "exception":
                self.rx.extend(exception_frame(2, slave=request[0]))
            else:
                words = [self.words.get(address + offset, 0)
                         for offset in range(quantity)]
                self.rx.extend(frame(words, slave=request[0]))
        return len(data)


class SerialFactory:
    def __init__(self, serial=None, **attrs):
        self.serial = serial
        self.attrs = attrs
        self.instances = []

    def __call__(self, **kwargs):
        serial = self.serial if self.serial is not None else GatewaySerial(**kwargs)
        if self.serial is not None:
            serial.kwargs.update(kwargs)
        for key, value in self.attrs.items():
            setattr(serial, key, value)
        self.instances.append(serial)
        return serial


def _make_token(tmp_path, value="test-gateway-token", mode=0o600):
    path = tmp_path / f"token-{uuid.uuid4().hex}"
    path.write_text(value)
    path.chmod(mode)
    return path


def _channel(channel_id="inverter_1", path=None, *, allowlist=None,
             serial_timeout_s=0.1, min_gap_ms=20.0, slave_id=1):
    intervals = allowlist or (
        GatewayAllowInterval(slave_id, 0x0404, 4),
        GatewayAllowInterval(slave_id, 0x0480, 62),
    )
    return GatewayChannelConfig(
        id=channel_id,
        serial_path=path or f"/dev/fake-gateway-{uuid.uuid4().hex}",
        slave_ids=(slave_id,),
        allowlist=tuple(intervals),
        serial_timeout_s=serial_timeout_s,
        serial_min_gap_ms=min_gap_ms,
        recovery_window_s=0.1,
    )


@contextmanager
def running_gateway(tmp_path, *, channels=None, token="test-gateway-token",
                    serial_factories=None, token_path=None, cert=None, key=None,
                    server_overrides=None):
    token_path = token_path or _make_token(tmp_path, token)
    channels = channels or {"inverter_1": _channel()}
    server_kwargs = dict(
        bind_address="127.0.0.1", port=0,
        protocol_version=PROTOCOL_VERSION, token_file=str(token_path),
        allowed_clients=("127.0.0.1/32", "::1/128"),
        max_request_bytes=4096, max_concurrent_requests=8,
        rate_limit_per_second=100.0, rate_limit_burst=200,
        channel_wait_timeout_s=0.0, request_timeout_s=4.0,
        duplicate_cache_ttl_s=60.0, duplicate_cache_max_entries=256,
        tls_cert_file=cert, tls_key_file=key)
    server_kwargs.update(server_overrides or {})
    config = GatewayConfig(server=GatewayServerConfig(**server_kwargs),
                           channels=channels)
    app = create_gateway_app(config, token=token,
                             serial_factories=serial_factories)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    result = {}
    ssl_context = None
    if cert:
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(cert, key)

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_context)
            await site.start()
            result.update(runner=runner,
                          port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    try:
        yield {"port": result["port"], "url": f"http://127.0.0.1:{result['port']}",
               "config": config, "token_path": token_path, "token": token,
               "ssl": ssl_context is not None}
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()
        for channel in channels.values():
            reset_channel_timing_for_tests(channel.serial_path)


def _client(port, token_path, *, channel="inverter_1", slave_id=1,
            network_timeout_s=4.0, use_tls=False, ca_file=None, address="127.0.0.1"):
    return RemoteRtuTransport(
        address, port=port, gateway_channel=channel, slave_id=slave_id,
        token_file=str(token_path), use_tls=use_tls, ca_file=ca_file,
        network_timeout_s=network_timeout_s)


def _http_request(port, method, path, *, body=None, token=None, headers=None,
                  timeout=5.0, use_tls=False, ca_file=None):
    if use_tls:
        context = ssl.create_default_context(cafile=ca_file)
        connection = http.client.HTTPSConnection("127.0.0.1", port,
                                                 timeout=timeout, context=context)
    else:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    request_headers = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode() if not isinstance(body, bytes) else body
        request_headers.setdefault("Content-Type", "application/json")
    if token is not None:
        request_headers["Authorization"] = f"Bearer {token}"
    try:
        connection.request(method, path, body=data, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        try:
            parsed = json.loads(raw.decode())
        except (UnicodeDecodeError, ValueError):
            parsed = None
        return response.status, parsed, raw
    finally:
        connection.close()


def test_gateway_success_health_and_no_autonomous_polling(tmp_path):
    serial_factory = SerialFactory()
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory}) as gateway:
        time.sleep(0.15)
        assert serial_factory.instances == []
        # Health/status is authenticated and never reads the inverter.
        status, envelope, _ = _http_request(
            gateway["port"], "GET", STATUS_ENDPOINT, token=gateway["token"])
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["gateway_session_id"]
        assert serial_factory.instances == []
        client = _client(gateway["port"], gateway["token_path"])
        try:
            assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
            diagnostics = client.diagnostics()
            assert diagnostics["successful_transactions"] == 1
            assert diagnostics["last_network_rtt_ms"] is not None
            assert diagnostics["last_gateway_processing_ms"] is not None
            assert diagnostics["last_serial_latency_ms"] is not None
            assert diagnostics["last_gateway_session_id"] == envelope["gateway_session_id"]
            assert diagnostics["gateway_serial_parameters"]["serial_baud"] == 9600
            assert diagnostics["last_gateway_reachable"] is True
            assert len(serial_factory.instances) == 1
            assert len(serial_factory.instances[0].writes) == 1
            health = client.health()
            assert health["request_status"] == "success"
            assert len(serial_factory.instances[0].writes) == 1
        finally:
            client.disconnect()


def test_gateway_configuration_example_and_validation(tmp_path):
    config = load_gateway_config(ROOT / "config.gateway.example.toml")
    assert config.server.protocol_version == PROTOCOL_VERSION
    assert config.server.bind_address == "127.0.0.1"
    assert "inverter_1" in config.channels
    channel = config.channels["inverter_1"]
    assert channel.serial_baud == 9600 and channel.serial_min_gap_ms == 20.0
    assert channel.allows_register_read(1, 0x0480, 62)
    assert not channel.allows_register_read(1, 0x0480, 63)
    assert not channel.allows_register_read(1, 0x0403, 1)
    assert "BH001F3R" not in (ROOT / "config.gateway.example.toml").read_text()
    assert "token =" not in (ROOT / "config.gateway.example.toml").read_text().lower()

    base = (ROOT / "config.gateway.example.toml").read_text()
    # Non-loopback plaintext binding must fail.
    bad = tmp_path / "bad.toml"
    bad.write_text(base.replace('bind_address = "127.0.0.1"',
                                'bind_address = "192.0.2.50"', 1))
    with pytest.raises(GatewayConfigurationError, match="requires TLS"):
        load_gateway_config(bad)
    # Loopback HTTP is allowed only explicitly loopback.
    bad.write_text(base.replace('bind_address = "127.0.0.1"',
                                'bind_address = "0.0.0.0"', 1))
    with pytest.raises(GatewayConfigurationError, match="requires TLS"):
        load_gateway_config(bad)
    # allowlist cannot span an unauthorized gap / outside quantity.
    bad.write_text(base + '''
[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1000
quantity = 2

[[channels.inverter_1.allowlist]]
slave_id = 1
address = 0x1004
quantity = 2
''')
    cfg = load_gateway_config(bad)
    cfg_channel = cfg.channels["inverter_1"]
    assert cfg_channel.allows_register_read(1, 0x1000, 2)
    assert not cfg_channel.allows_register_read(1, 0x1002, 4)
    # Invalid fields and permissions.
    bad.write_text(base.replace("serial_min_gap_ms = 20.0",
                                "serial_min_gap_ms = 5.0", 1))
    with pytest.raises(GatewayConfigurationError, match="20"):
        load_gateway_config(bad)
    bad.write_text(base.replace('serial_baud = 9600',
                                'serial_baud = 9600\nunsupported_option = 1', 1))
    with pytest.raises(GatewayConfigurationError, match="unsupported field"):
        load_gateway_config(bad)
    token = _make_token(tmp_path, mode=0o644)
    with pytest.raises(GatewayConfigurationError, match="permissions"):
        load_gateway_token(token)
    with pytest.raises(TransportConfigurationError, match="permissions"):
        _client(1, token)


def test_gateway_request_validation_allowlist_and_no_writes(tmp_path):
    serial_factory = SerialFactory()
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}", allowlist=(
        GatewayAllowInterval(1, 0x0404, 4),
        GatewayAllowInterval(1, 0x0400, 1),
        GatewayAllowInterval(1, 0x0408, 1),
    ))
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory}) as gateway:
        token = gateway["token"]
        port = gateway["port"]
        base = {"protocol": PROTOCOL_VERSION, "request_id": "req-1",
                "channel": "inverter_1", "slave_id": 1,
                "register_address": 0x0404, "quantity": 4}
        # No auth / wrong auth.
        status, envelope, _ = _http_request(port, "POST", READ_ENDPOINT, body=base)
        assert status == 401 and envelope["error_category"] == "authentication_error"
        status, envelope, _ = _http_request(port, "POST", READ_ENDPOINT, body=base,
                                            token="wrong")
        assert status == 401
        # Valid request.
        status, envelope, _ = _http_request(port, "POST", READ_ENDPOINT, body=base,
                                            token=token)
        assert status == 200 and envelope["raw_words"] == [2, 1, 3, 4]
        assert serial_factory.instances[0].writes and len(serial_factory.instances[0].writes) == 1
        cases = [
            ({**base, "request_id": "not-allowed-1", "register_address": 0x0405}, 403,
             "register_not_allowed"),
            ({**base, "request_id": "gap-cross", "register_address": 0x0400,
              "quantity": 9}, 403, "register_not_allowed"),
            ({**base, "request_id": "quantity-zero", "quantity": 0}, 400, "invalid_request"),
            ({**base, "request_id": "slave-2", "slave_id": 2}, 403, "slave_not_allowed"),
            ({**base, "request_id": "broadcast", "slave_id": 0}, 403, "slave_not_allowed"),
            ({**base, "request_id": "bad-channel", "channel": "unknown"}, 403,
             "channel_not_allowed"),
            ({**base, "request_id": "bad-protocol", "protocol": "other/1"}, 400,
             "unsupported_protocol"),
            ({**base, "request_id": "extra-field", "function_code": 6}, 400,
             "invalid_request"),
        ]
        for payload, expected_status, category in cases:
            status, envelope, _ = _http_request(
                port, "POST", READ_ENDPOINT, body=payload, token=token)
            assert status == expected_status, (payload, status, envelope)
            assert envelope["error_category"] == category
        # Oversized network request rejected before serial dispatch.
        status, envelope, _ = _http_request(
            port, "POST", READ_ENDPOINT,
            body=b"x" * 5000, token=token)
        assert status == 413 and envelope["error_category"] == "payload_too_large"
        # Invalid JSON rejected.
        status, envelope, _ = _http_request(
            port, "POST", READ_ENDPOINT, body=b"{not json", token=token)
        assert status == 400 and envelope["error_category"] == "invalid_json"
        assert len(serial_factory.instances[0].writes) == 1


def test_gateway_duplicate_request_suppression_and_conflict(tmp_path):
    serial = GatewaySerial()
    serial.write_delay = 0.25
    factory = SerialFactory(serial)
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}",
                       serial_timeout_s=1.0)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory}) as gateway:
        payload = {"protocol": PROTOCOL_VERSION, "request_id": "duplicate-1",
                   "channel": "inverter_1", "slave_id": 1,
                   "register_address": 0x0404, "quantity": 4}
        results = []

        def send(entry):
            results.append(_http_request(gateway["port"], "POST", READ_ENDPOINT,
                                          body=entry, token=gateway["token"]))

        first = threading.Thread(target=send, args=(payload,))
        first.start()
        time.sleep(0.05)
        send(payload)  # in-flight duplicate
        first.join(3)
        assert len(serial.writes) == 1
        statuses = sorted((item[0], item[1].get("error_category") or
                           item[1].get("request_status")) for item in results)
        assert (409, "duplicate_in_flight") in statuses
        assert (200, "success") in statuses
        status, cached, _ = _http_request(
            gateway["port"], "POST", READ_ENDPOINT, body=payload,
            token=gateway["token"])
        assert status == 200 and cached.get("duplicate_of_cached") is True
        assert cached["raw_words"] == [2, 1, 3, 4]
        assert len(serial.writes) == 1
        conflict = {**payload, "register_address": 0x0405, "quantity": 1}
        status, envelope, _ = _http_request(
            gateway["port"], "POST", READ_ENDPOINT, body=conflict,
            token=gateway["token"])
        assert status == 409 and envelope["error_category"] == "request_id_conflict"
        assert len(serial.writes) == 1


def test_gateway_busy_and_rate_limit_responses(tmp_path):
    serial = GatewaySerial()
    serial.write_delay = 0.25
    factory = SerialFactory(serial)
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}",
                       serial_timeout_s=1.0)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory},
                         server_overrides={"max_concurrent_requests": 1}) as gateway:
        payloads = [
            {"protocol": PROTOCOL_VERSION, "request_id": f"busy-{index}",
             "channel": "inverter_1", "slave_id": 1,
             "register_address": 0x0404, "quantity": 4}
            for index in range(2)]
        responses = []

        def send(entry):
            responses.append(_http_request(gateway["port"], "POST", READ_ENDPOINT,
                                           body=entry, token=gateway["token"]))

        first = threading.Thread(target=send, args=(payloads[0],))
        first.start()
        time.sleep(0.05)
        send(payloads[1])
        first.join(3)
        assert any(status == 503 and envelope.get("error_category") == "gateway_busy"
                   for status, envelope, _ in responses)
        assert any(status == 200 for status, _, _ in responses)
        assert len(serial.writes) == 1

    serial2 = GatewaySerial()
    factory2 = SerialFactory(serial2)
    channel2 = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}")
    with running_gateway(tmp_path, channels={"inverter_1": channel2},
                         serial_factories={"inverter_1": factory2},
                         server_overrides={"rate_limit_per_second": 0.5,
                                           "rate_limit_burst": 1}) as gateway:
        payload = {"protocol": PROTOCOL_VERSION, "request_id": "rate-1",
                   "channel": "inverter_1", "slave_id": 1,
                   "register_address": 0x0404, "quantity": 4}
        status, envelope, _ = _http_request(
            gateway["port"], "POST", READ_ENDPOINT, body=payload,
            token=gateway["token"])
        assert status == 200
        second = {**payload, "request_id": "rate-2"}
        status, envelope, _ = _http_request(
            gateway["port"], "POST", READ_ENDPOINT, body=second,
            token=gateway["token"])
        assert status == 429 and envelope["error_category"] == "rate_limited"
        assert envelope["request_id"] == "rate-2"
        assert len(serial2.writes) == 1


def test_gateway_serial_timeout_quarantine_and_reachable_gateway(tmp_path):
    serial = GatewaySerial(mode="silent")
    factory = SerialFactory(serial)
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}",
                       serial_timeout_s=0.05)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory}) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=1.0)
        try:
            with pytest.raises(TransportTimeoutError):
                client.read_holding_registers(0x0404, 4)
            diagnostics = client.diagnostics()
            assert diagnostics["last_gateway_reachable"] is True
            assert diagnostics["gateway_state"] == "reachable"
            assert diagnostics["serial_timeouts"] == 1
            assert len(serial.writes) == 1
            # Immediately after failure the serial channel is quarantined; no
            # second physical request is transmitted.
            with pytest.raises(TransportConnectionLostError) as error:
                client.read_holding_registers(0x0404, 4)
            assert getattr(error.value, "gateway_quarantined", False) is True
            assert len(serial.writes) == 1
            time.sleep(0.14)
            serial.mode = "normal"
            assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
            assert len(serial.writes) == 2
            health = client.health()
            channel_status = health["channels"][0]
            assert channel_status["serial_parameters"]["serial_baud"] == 9600
            assert channel_status["allowlist_interval_count"] == 2
        finally:
            client.disconnect()


def test_gateway_preserves_raw_failure_evidence_and_modbus_exception(tmp_path):
    serial = GatewaySerial(mode="malformed")
    factory = SerialFactory(serial)
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}",
                       serial_timeout_s=0.05)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory}) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=1.0)
        try:
            with pytest.raises(TransportProtocolError) as error:
                client.read_holding_registers(0x0404, 4)
            malformed = frame([1, 2, 3, 4])
            assert getattr(error.value, "raw_bytes", b"") == \
                malformed[:-1] + bytes((malformed[-1] ^ 0xFF,))
            assert getattr(error.value, "gateway_quarantined", False) is True
            assert len(serial.writes) == 1
        finally:
            client.disconnect()

    serial2 = GatewaySerial(mode="exception")
    factory2 = SerialFactory(serial2)
    channel2 = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}",
                        serial_timeout_s=0.05)
    with running_gateway(tmp_path, channels={"inverter_1": channel2},
                         serial_factories={"inverter_1": factory2}) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=1.0)
        try:
            with pytest.raises(TransportModbusExceptionError) as error:
                client.read_holding_registers(0x0404, 4)
            assert error.value.exception_code == 2
            assert error.value.raw_bytes == exception_frame(2)
            serial2.mode = "normal"
            time.sleep(0.11)
            assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
        finally:
            client.disconnect()


def test_gateway_network_timeout_during_serial_does_not_release_ownership(tmp_path):
    serial = GatewaySerial()
    serial.write_delay = 0.5
    factory = SerialFactory(serial)
    path = f"/dev/fake-gw-{uuid.uuid4().hex}"
    channel = _channel(path=path, serial_timeout_s=1.0)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory},
                         server_overrides={"request_timeout_s": 4.0}) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=0.05)
        started = time.monotonic()
        try:
            with pytest.raises(TransportNetworkTimeoutError):
                client.read_holding_registers(0x0404, 4)
            assert time.monotonic() - started < 0.5
            assert len(serial.writes) == 1
            # While the physical operation is still executing, no second
            # request may overlap or be dispatched.
            second = _client(gateway["port"], gateway["token_path"],
                             network_timeout_s=1.0)
            try:
                with pytest.raises(TransportGatewayBusyError):
                    second.read_holding_registers(0x0404, 1)
            finally:
                second.disconnect()
            assert len(serial.writes) == 1
            time.sleep(0.6)
            # After the bounded operation completes, a new request succeeds.
            third = _client(gateway["port"], gateway["token_path"],
                            network_timeout_s=1.0)
            try:
                assert third.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
            finally:
                third.disconnect()
        finally:
            client.disconnect()
    # Gateway cleanup released serial ownership.
    replacement = ModbusRtuTransport(path, serial_factory=SerialFactory(GatewaySerial()))
    replacement.disconnect()


def test_gateway_authentication_and_client_restrictions(tmp_path):
    serial_factory = SerialFactory()
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory},
                         server_overrides={"allowed_clients": ("192.0.2.0/24",)}) as gateway:
        status, envelope, _ = _http_request(
            gateway["port"], "POST", READ_ENDPOINT,
            body={"protocol": PROTOCOL_VERSION, "request_id": "x",
                  "channel": "inverter_1", "slave_id": 1,
                  "register_address": 0x0404, "quantity": 4},
            token=gateway["token"])
        assert status == 403 and envelope["error_category"] == "forbidden_client"
        assert serial_factory.instances == []
    wrong_token = _make_token(tmp_path, "wrong-token")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory}) as gateway:
        client = _client(gateway["port"], wrong_token)
        try:
            with pytest.raises(TransportAuthenticationError):
                client.read_holding_registers(0x0404, 4)
            assert serial_factory.instances == []
        finally:
            client.disconnect()


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl unavailable")
def test_gateway_tls_verification_and_invalid_certificate(tmp_path):
    def generate(name):
        cert = tmp_path / f"{name}.crt"
        key = tmp_path / f"{name}.key"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-days", "1", "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
            "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True, timeout=30)
        return cert, key

    good_cert, good_key = generate("good")
    bad_cert, _bad_key = generate("bad")
    serial_factory = SerialFactory()
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory},
                         cert=str(good_cert), key=str(good_key)) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=2.0, use_tls=True,
                         ca_file=str(good_cert))
        try:
            assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
        finally:
            client.disconnect()
        bad_client = _client(gateway["port"], gateway["token_path"],
                             network_timeout_s=2.0, use_tls=True,
                             ca_file=str(bad_cert))
        before = len(serial_factory.instances[0].writes)
        try:
            with pytest.raises(TransportTlsError):
                bad_client.read_holding_registers(0x0404, 4)
        finally:
            bad_client.disconnect()
        assert len(serial_factory.instances[0].writes) == before


def test_gateway_restart_connection_loss_and_new_session(tmp_path):
    serial_factory = SerialFactory()
    channel = _channel(path=f"/dev/fake-gw-{uuid.uuid4().hex}")
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory}) as gateway:
        client = _client(gateway["port"], gateway["token_path"],
                         network_timeout_s=1.0)
        assert client.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
        first_session = client.diagnostics()["last_gateway_session_id"]
        port = gateway["port"]
        token_path = gateway["token_path"]
    # Server stopped; next call reports gateway unavailable, not electrical data.
    with pytest.raises(TransportGatewayUnavailableError):
        client.read_holding_registers(0x0404, 4)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": serial_factory}) as gateway2:
        replacement = _client(gateway2["port"], gateway2["token_path"],
                              network_timeout_s=1.0)
        try:
            assert replacement.read_holding_registers(0x0404, 4) == [2, 1, 3, 4]
            second_session = replacement.diagnostics()["last_gateway_session_id"]
            assert second_session != first_session
        finally:
            replacement.disconnect()
    client.disconnect()


def test_gateway_import_boundary_excludes_viewer_database_and_acquisition():
    code = (
        "import sys\n"
        "import ari_sofar.gateway.config, ari_sofar.gateway.server, ari_sofar.gateway.cli\n"
        "for forbidden in ('ari_sofar.storage', 'ari_sofar.web', "
        "'ari_sofar.acquisition', 'ari_sofar.decoder', 'ari_sofar.calculations', "
        "'ari_sofar.web.application', 'ari_sofar.web.queries'):\n"
        "    assert forbidden not in sys.modules, forbidden\n"
        "import sys; assert 'serial' not in sys.modules\n"
    )
    result = subprocess.run([__import__("sys").executable, "-c", code],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_gateway_cli_check_validates_without_hardware_or_socket(tmp_path, capsys):
    from ari_sofar.gateway import cli
    token = _make_token(tmp_path)
    config_path = tmp_path / "gateway.toml"
    source = (ROOT / "config.gateway.example.toml").read_text().replace(
        'token_file = "~/.config/ari-sofar-gateway/token"',
        f'token_file = "{token}"')
    config_path.write_text(source)
    assert cli.main(["--config", str(config_path), "--check"]) == 0
    assert "Gateway configuration valid" in capsys.readouterr().out
    bad = tmp_path / "bad-gateway.toml"
    bad.write_text(source.replace('bind_address = "127.0.0.1"',
                                  'bind_address = "192.0.2.60"'))
    assert cli.main(["--config", str(bad), "--check"]) == 2
    assert "requires TLS" in capsys.readouterr().err
