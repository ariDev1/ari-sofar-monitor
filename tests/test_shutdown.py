"""Synthetic graceful-shutdown regressions (no devices, network or production data)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
import threading
import time

from aiohttp import ClientSession, WSMsgType, web

from ari_sofar.control.system_log import SystemLogStore, make_event
from ari_sofar.devices import Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ems_runtime import (CATALOGUE, build_production_db, make_config,
                              synthetic_device)

ROOT = Path(__file__).parents[1]


class ImmediateTransport:
    def __init__(self):
        self.reads = []
        self.disconnected = 0
        self.disconnected_event = threading.Event()

    def read_holding_registers(self, address, count):
        self.reads.append(address)
        return [0] * count

    def disconnect(self):
        self.disconnected += 1
        self.disconnected_event.set()


class BlockingTransport(ImmediateTransport):
    def __init__(self, hold_seconds: float = 1.5):
        super().__init__()
        self.hold_seconds = hold_seconds
        self.read_started = threading.Event()
        self.release = threading.Event()
        self.first_read = True
        self._lock = threading.Lock()

    def read_holding_registers(self, address, count):
        with self._lock:
            self.reads.append(address)
            first = self.first_read
            self.first_read = False
        self.read_started.set()
        if first:
            # Waits for the test or for a bounded transport timeout.
            self.release.wait(timeout=self.hold_seconds)
        return [0] * count


def _shutdown_app(tmp_path, transport, *, ems=True):
    home = synthetic_device("inverter_home", "ARI synthetic")
    production = tmp_path / "production.sqlite"
    now = datetime.now(timezone.utc) - timedelta(seconds=2)
    build_production_db(production, [home], offsets=(0, 1), start=now)
    config = tmp_path / "config.toml"
    config.write_text(
        f'database = "{production.name}"\nretention_hours = 6\n'
        "system_log_max_size_mb = 50\n")
    settings = Settings(
        str(production),
        str(ROOT / "registers/sofar_hyd_g3.toml"),
        (home,),
        retention_hours=6,
        system_log_max_size_mb=50,
    )
    ems_config = make_config(tmp_path, [home]) if ems else None
    app = create_app(
        settings,
        {home.id: CATALOGUE},
        str(production),
        start_workers=True,
        transport_factory=lambda _device: transport,
        config_path=str(config),
        ems_config=ems_config,
    )
    return app, app[RUNTIME], production, home


async def _start_server(app, *, shutdown_timeout=10.0):
    runner = web.AppRunner(app, shutdown_timeout=shutdown_timeout)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port


def _system_log_messages(path):
    store = SystemLogStore(path, read_only=True)
    try:
        events, _ = store.list_events(limit=5000)
        return events
    finally:
        store.close()


def test_shutdown_closes_websockets_flushes_log_and_survives_readers(tmp_path):
    transport = ImmediateTransport()
    app, runtime, production, home = _shutdown_app(tmp_path, transport)
    result = {}

    async def scenario():
        runner, port = await _start_server(app, shutdown_timeout=10.0)
        session = ClientSession()
        clients = []
        readers = []
        cleaned = False
        try:
            # Acquisition and independent EMS retention are active before shutdown;
            # no live research recording runner is started by the service.
            deadline = time.monotonic() + 3.0
            while not transport.reads and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert transport.reads
            assert runtime.ems_runner is None
            assert runtime.ems_prune_task is not None
            assert not hasattr(runtime, "ems_recording")
            # Multiple tabs of both live streams.
            for _ in range(2):
                clients.append(await session.ws_connect(
                    f"http://127.0.0.1:{port}/ws/v1/measurements"))
                ws = await session.ws_connect(
                    f"http://127.0.0.1:{port}/ws/v1/system-log")
                status = await ws.receive_json(timeout=5)
                assert status["type"] == "status"
                clients.append(ws)
            # Pending operational log burst not explicitly flushed.
            for index in range(300):
                runtime.system_log.record_event(make_event(
                    event_type=f"shutdown_burst_{index}",
                    message=f"Shutdown burst {index:04d}",
                    category="system", severity="INFO", source="Application"))
            # Concurrent SQLite readers on measurement and System Log stores.
            for path in (production, runtime.system_log.path):
                if Path(path).is_file():
                    reader = sqlite3.connect(path)
                    reader.execute("BEGIN")
                    reader.execute("SELECT count(*) FROM cycles" if path == production
                                   else "SELECT count(*) FROM system_log_events").fetchone()
                    readers.append(reader)
            started = time.monotonic()
            try:
                await asyncio.wait_for(runner.cleanup(), timeout=3.0)
                cleaned = True
            except asyncio.TimeoutError:
                raise AssertionError("graceful shutdown blocked on WebSocket handlers")
            result["shutdown_s"] = time.monotonic() - started
            # Server sent a going-away close frame; handlers exited and released queues.
            for ws in clients:
                deadline = time.monotonic() + 2.0
                close_code = None
                while time.monotonic() < deadline:
                    message = await ws.receive(timeout=1.0)
                    if message.type == WSMsgType.CLOSE:
                        close_code = message.data
                        break
                    assert message.type in (WSMsgType.TEXT, WSMsgType.BINARY)
                assert close_code == 1001
            assert not runtime._websockets
            assert not runtime._websocket_tasks
            assert not runtime.subscribers
            assert not runtime.system_log_subscribers
        finally:
            for reader in readers:
                try:
                    reader.commit()
                    reader.close()
                except Exception:
                    pass
            for ws in clients:
                if not ws.closed:
                    await ws.close()
            await session.close()
            if not cleaned:
                # cleanup already ran on success; ensure server teardown on failure.
                await runner.cleanup()

    asyncio.run(scenario())
    assert result["shutdown_s"] < 3.0
    assert runtime._shutdown_started is True
    assert runtime.stop.is_set()
    assert runtime.ownership is None
    assert runtime.workers == {}
    assert runtime.ems_runner is None
    assert runtime.executor._shutdown is True
    assert runtime._system_log_monitor_task is None
    assert runtime.ems_prune_task is None
    assert transport.disconnected >= 1
    events = _system_log_messages(runtime.system_log.path)
    messages = {event["message"] for event in events}
    assert all(f"Shutdown burst {index:04d}" in messages for index in range(300))
    assert any(event["event_type"] == "application_stopped" for event in events)
    assert any(event["event_type"] == "worker_stopped" for event in events)
    # The concurrent readers can still complete cleanly after shutdown.
    with sqlite3.connect(production) as db:
        assert db.execute("SELECT count(*) FROM cycles").fetchone()[0] >= 1


def test_shutdown_bounds_unresponsive_websocket_close(tmp_path):
    app, runtime, _production, _home = _shutdown_app(
        tmp_path, ImmediateTransport())

    async def scenario():
        runner, port = await _start_server(app, shutdown_timeout=10.0)
        session = ClientSession()
        ws = await session.ws_connect(
            f"http://127.0.0.1:{port}/ws/v1/system-log", autoclose=False)
        try:
            status = await ws.receive_json(timeout=5)
            assert status["type"] == "status"
            started = time.monotonic()
            await asyncio.wait_for(runner.cleanup(), timeout=3.0)
            elapsed = time.monotonic() - started
            assert elapsed < 2.5
            assert not runtime._websockets
            assert not runtime._websocket_tasks
        finally:
            if not ws.closed:
                await ws.close()
            await session.close()

    asyncio.run(scenario())
    assert runtime.ownership is None


def test_shutdown_pauses_pending_acquisition_and_preserves_partial_evidence(tmp_path):
    transport = BlockingTransport(hold_seconds=1.5)
    app, runtime, production, home = _shutdown_app(tmp_path, transport)
    result = {}

    async def scenario():
        runner, _port = await _start_server(app, shutdown_timeout=10.0)
        cleaned = False
        try:
            assert await asyncio.to_thread(transport.read_started.wait, 3.0)
            started = time.monotonic()
            shutdown = asyncio.create_task(runner.cleanup())
            await asyncio.sleep(0.05)
            # Shutdown marks the gate closed before waiting for the in-flight read.
            assert runtime.stop.is_set()
            assert runtime.controls[home.id].requested is False
            transport.release.set()
            await asyncio.wait_for(shutdown, timeout=3.0)
            cleaned = True
            result["shutdown_s"] = time.monotonic() - started
        finally:
            if not cleaned:
                await runner.cleanup()

    asyncio.run(scenario())
    assert result["shutdown_s"] < 2.5
    assert len(transport.reads) == 1  # no new block after shutdown paused the gate
    assert transport.disconnected >= 1
    assert runtime.ownership is None
    # The in-flight block was persisted before the worker stopped.
    with sqlite3.connect(production) as db:
        cycles = db.execute(
            "SELECT communication_outcome FROM cycles ORDER BY started_at DESC"
        ).fetchall()
        blocks = db.execute("SELECT count(*) FROM blocks").fetchone()[0]
    assert any(row[0] == "paused" for row in cycles)
    assert blocks >= 1
    events = _system_log_messages(runtime.system_log.path)
    assert any(event["event_type"] == "worker_stopped" for event in events)
    assert any(event["event_type"] == "application_stopped" for event in events)
