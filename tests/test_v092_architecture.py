"""v0.9.2 architecture, transport foundation, logging and acquisition lifecycle."""
from __future__ import annotations

import ast
import logging
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from ari_sofar.acquisition import (_disconnect, _serialized_channel,
                                   acquire_cycle, run_worker)
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import Store
from ari_sofar.transport.base import RegisterTransport
from ari_sofar.transport.errors import (
    TransportConfigurationError, TransportConnectionError,
    TransportConnectionLostError, TransportInvalidResponseError,
    TransportProtocolError, TransportTimeoutError, UnsupportedTransportError,
    classify_transport_exception, startup_failure_outcome)
from ari_sofar.transport.factory import (build_transport, supported_transport_ids,
                                         validate_transport)

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")


def _module_import_graph():
    graph = {}
    for path in (ROOT / "src/ari_sofar").rglob("*.py"):
        relative = path.relative_to(ROOT / "src").with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        module = ".".join(parts)
        tree = ast.parse(path.read_text())
        package_parts = parts if path.name == "__init__.py" else parts[:-1]
        imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("ari_sofar"):
                        imports.add(alias.name)
                    elif alias.name == "ari_sofar":
                        imports.add("ari_sofar")
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    if node.level > len(package_parts):
                        continue
                    base_parts = package_parts[:len(package_parts) - node.level + 1]
                    base = ".".join(base_parts)
                    target = f"{base}.{node.module}" if node.module else base
                else:
                    target = node.module or ""
                if target.startswith("ari_sofar"):
                    imports.add(target)
                    for alias in node.names:
                        imports.add(f"{target}.{alias.name}")
        graph[module] = imports
    return graph


def test_cli_and_web_application_module_imports_are_acyclic_and_both_orders_work():
    graph = _module_import_graph()
    assert "ari_sofar.cli" in graph and "ari_sofar.web.application" in graph
    assert not any(name.startswith("ari_sofar.cli")
                   for name in graph["ari_sofar.web.application"])
    # No top-level package-internal import cycle remains.
    visiting, visited = set(), set()

    def visit(node):
        if node in visiting:
            raise AssertionError(f"import cycle through {node}")
        if node in visited:
            return
        visiting.add(node)
        for target in graph.get(node, ()):
            if target in graph:
                visit(target)
            else:
                parent = target.rsplit(".", 1)[0]
                if parent in graph:
                    visit(parent)
        visiting.remove(node)
        visited.add(node)

    for module in graph:
        visit(module)
    for order in (("ari_sofar.web.application", "ari_sofar.cli"),
                  ("ari_sofar.cli", "ari_sofar.web.application")):
        code = f"import {order[0]}; import {order[1]}"
        result = subprocess.run([sys.executable, "-c", code],
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
    evidence_export = (ROOT / "src/ari_sofar/evidence_export.py").read_text()
    assert "ari_sofar.web" not in evidence_export
    assert ".web." not in evidence_export


def test_transport_registry_is_authoritative_and_unsupported_remains_unavailable(
        monkeypatch):
    assert supported_transport_ids() == ("solarman_v5", "modbus_rtu", "remote_rtu")
    fake = SimpleNamespace(
        id="synthetic", transport="modbus_rtu_rs485", address="SET_LOCALLY",
        port=8899, logger_serial=0, slave_id=1)
    with pytest.raises(UnsupportedTransportError, match="unsupported transport"):
        validate_transport(fake)
    with pytest.raises(UnsupportedTransportError):
        build_transport(fake)
    with pytest.raises(TransportConfigurationError, match="reachable logger address"):
        validate_transport(SimpleNamespace(
            id="synthetic", transport="solarman_v5", address="SET_LOCALLY",
            port=8899, logger_serial=0, slave_id=1))
    constructed = []

    class FakeTransport(RegisterTransport):
        def __init__(self, address, serial, port, slave_id, socket_timeout=5):
            constructed.append((address, serial, port, slave_id, socket_timeout))

        def read_holding_registers(self, register_addr, quantity):
            return [0] * quantity

        def disconnect(self):
            pass

    monkeypatch.setattr(
        "ari_sofar.transport.solarman_v5.SolarmanV5Transport", FakeTransport)
    device = SimpleNamespace(
        id="synthetic", transport="solarman_v5", address="192.0.2.10",
        port=8899, logger_serial=12345, slave_id=1)
    built = build_transport(device, socket_timeout=2)
    assert isinstance(built, FakeTransport)
    assert constructed == [("192.0.2.10", 12345, 8899, 1, 2.0)]


def test_transport_error_taxonomy_and_solarman_mapping(monkeypatch):
    assert classify_transport_exception(TransportConnectionError("x")) == \
        "connection_error"
    assert classify_transport_exception(TransportConnectionLostError("x")) == \
        "connection_lost"
    assert classify_transport_exception(TransportTimeoutError("x")) == "timeout"
    assert classify_transport_exception(TransportProtocolError("x")) == \
        "protocol_error"
    assert classify_transport_exception(TransportInvalidResponseError("x")) == \
        "invalid_response"
    assert classify_transport_exception(TimeoutError("x")) == "timeout"
    assert classify_transport_exception(OSError("x")) == "connection_error"
    assert classify_transport_exception(ValueError("config")) == \
        "configuration_error"
    assert startup_failure_outcome(OSError("refused")) == "connection_error"
    assert startup_failure_outcome(TimeoutError("timeout")) == "connection_error"
    assert startup_failure_outcome(ValueError("bad configuration")) == \
        "configuration_error"

    # Synthetic adapter boundary without network or physical device access.
    from ari_sofar.transport.solarman_v5 import SolarmanV5Transport
    transport = SolarmanV5Transport.__new__(SolarmanV5Transport)

    class V5FrameError(Exception):
        pass

    class NoSocketAvailableError(Exception):
        pass

    cases = [
        (NoSocketAvailableError("Connection closed on read"),
         TransportConnectionLostError),
        (TimeoutError("socket timed out"), TransportTimeoutError),
        (V5FrameError("bad checksum"), TransportProtocolError),
        (ConnectionResetError("reset"), TransportConnectionLostError),
        (OSError("network down"), TransportConnectionError),
    ]
    for exc, expected in cases:
        class Logger:
            def read_holding_registers(self, register_addr, quantity, error=exc):
                raise error

        # The adapter recognizes optional library exception class names even
        # when pysolarmanv5 is not installed in the test environment.
        transport._logger = Logger()
        with pytest.raises(expected):
            transport.read_holding_registers(0x0480, 4)


def test_confirmed_connection_loss_short_circuits_remaining_essential_blocks(
        tmp_path):
    class LostTransport:
        def __init__(self):
            self.calls = []

        def read_holding_registers(self, address, count):
            self.calls.append((address, count))
            raise TransportConnectionLostError("connection closed on read")

        def disconnect(self):
            pass

    transport = LostTransport()
    store = Store(tmp_path / "lost.sqlite")
    try:
        cycle_id, blocks, overrun = acquire_cycle(
            DEVICE, transport, CATALOGUE, store)
        assert transport.calls == [(0x0480, 62)]
        assert len(blocks) == 1
        assert blocks[0].outcome == "communication_error"
        assert blocks[0].error_category == "connection_lost"
        assert store.db.execute(
            "SELECT communication_outcome FROM cycles WHERE cycle_id=?",
            (cycle_id,)).fetchone()[0] == "partial_failure"
        assert store.db.execute(
            "SELECT COUNT(*) FROM blocks").fetchone()[0] == 1
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] == 0
    finally:
        store.close()

    # Timeouts / request-specific failures still record all essential block
    # attempts rather than silently skipping required evidence.
    class TimeoutTransport:
        def __init__(self):
            self.calls = []

        def read_holding_registers(self, address, count):
            self.calls.append((address, count))
            raise TimeoutError("request timeout")

        def disconnect(self):
            pass

    timeout_transport = TimeoutTransport()
    store = Store(tmp_path / "timeout.sqlite")
    try:
        _, blocks, _ = acquire_cycle(DEVICE, timeout_transport, CATALOGUE, store)
        assert timeout_transport.calls == [
            (0x0480, 62), (0x0584, 6), (0x0604, 6)]
        assert len(blocks) == 3
        assert all(block.error_category == "timeout" for block in blocks)
    finally:
        store.close()


def test_teardown_lock_timeout_still_attempts_transport_disconnect(
        tmp_path, monkeypatch):
    import ari_sofar.acquisition as acquisition
    monkeypatch.setattr(acquisition, "LOCK_TIMEOUT", 0.02)
    locked = threading.Event()
    release = threading.Event()

    def holder():
        with _serialized_channel(DEVICE):
            locked.set()
            release.wait(3)

    thread = threading.Thread(target=holder)
    thread.start()
    assert locked.wait(2)

    class Disconnectable:
        def __init__(self):
            self.disconnected = 0

        def disconnect(self):
            self.disconnected += 1

    transport = Disconnectable()
    try:
        with pytest.raises(acquisition.ChannelLockError):
            _disconnect(DEVICE, transport)
        assert transport.disconnected == 1
    finally:
        release.set()
        thread.join(3)


def test_worker_disconnects_on_stop_and_repeated_start_stop_cleanup(tmp_path):
    class CleanTransport:
        def __init__(self):
            self.disconnects = 0

        def read_holding_registers(self, address, count):
            return [0] * count

        def disconnect(self):
            self.disconnects += 1

    store = Store(tmp_path / "lifecycle.sqlite")
    try:
        transports = []

        def factory(device):
            transport = CleanTransport()
            transports.append(transport)
            return transport

        assert run_worker(DEVICE, factory, CATALOGUE, store, cycles=1) == 1
        assert len(transports) == 1 and transports[0].disconnects == 1
        stop = threading.Event()
        thread = threading.Thread(target=lambda: run_worker(
            DEVICE, factory, CATALOGUE, store, cycles=None, stop_event=stop))
        thread.start()
        time.sleep(0.05)
        stop.set()
        thread.join(5)
        assert not thread.is_alive()
        assert all(item.disconnects == 1 for item in transports)
    finally:
        store.close()


def test_structured_logging_redacts_credentials_and_serials(tmp_path):
    from ari_sofar.observability import (configure_logging, log_event,
                                         redact_text, structured_message)
    message = structured_message(
        "worker_failure", device_id="dev-a", password="secret-value",
        logger_serial=987654321, error="Basic dXNlcjpwYXNz")
    assert "secret-value" not in message
    assert "987654321" not in message
    assert "dXNlcjpwYXNz" not in message
    assert "event=worker_failure" in message and "device_id=dev-a" in message
    assert "redacted" in redact_text("Authorization: Basic dXNlcjpwYXNz")
    log_file = tmp_path / "service.log"
    logger = configure_logging(level="INFO", log_file=log_file, force=True)
    try:
        log_event(logger, logging.WARNING, "retention_failure",
                  device_id="dev-a", error="disk full", password="nope")
        for handler in logger.handlers:
            handler.flush()
        content = log_file.read_text()
        assert "event=retention_failure" in content
        assert "nope" not in content
        assert log_file.stat().st_mode & 0o777 == 0o600
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def test_solarman_queue_empty_timeout_maps_and_disconnects(monkeypatch):
    import queue
    from ari_sofar.transport import solarman_v5

    class Logger:
        def __init__(self):
            self.disconnected = 0

        def read_holding_registers(self, **_kwargs):
            raise queue.Empty()

        def disconnect(self):
            self.disconnected += 1

    logger = Logger()
    transport = object.__new__(solarman_v5.SolarmanV5Transport)
    transport._logger = logger
    with pytest.raises(TransportTimeoutError, match="SOLARMAN request timeout"):
        transport.read_holding_registers(0x1110, 1)
    assert logger.disconnected == 1


def test_token_matches_handles_non_ascii_without_crashing():
    from ari_sofar.gateway.security import token_matches
    assert token_matches("synthetic-token", "synthetic-token") is True
    assert token_matches("synthetic-token", "wrong") is False
    assert token_matches("tökén", "tökén") is True
    assert token_matches("tökén", "token") is False
    assert token_matches(None, "token") is False
