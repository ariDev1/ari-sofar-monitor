#!/usr/bin/env python3
"""Offline synthetic Phase 8.2C resource/reliability benchmarks.

This tool is intentionally network-free (except a synthetic loopback fixture
for the gateway logging benchmark), serial-port-free and production-state-free.
It can be pointed at a baseline or candidate source tree with ``--source-root``
so the identical synthetic workload can be run against commit f9a5b15 and the
current working tree.

Metrics (NET-01..05 / RES-01..03 representative):
  a) owner snapshot uncompressed/gzip bytes and last_success duplication
  b) shared_snapshot cache fetch count / failed-cycle fetch amplification
  c) direct owner snapshot latency and latency during a simulated cycle
  d) System Log remote steady-state poll payload bytes and EventLog read time
  e) persistent history full/incremental response payload bytes
  f) Viewer repeated-request RSS growth/plateau in an isolated subprocess
  g) Modbus RTU thread creation per synthetic transactions + gateway INFO logs
  h) slow-fsync ownership/cycle timing and ownership checks per cycle

Generated JSON is diagnostic only and must not be committed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gzip
import importlib
import json
import logging
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from types import SimpleNamespace
import uuid


ROOT_DEFAULT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# generic helpers (stdlib only until source root is selected)
# ---------------------------------------------------------------------------
class FakeClock:
    def __init__(self, base: datetime | None = None):
        self.now = 0.0
        self.base = base or T0

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> datetime:
        return self.base + timedelta(seconds=self.now)

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _json_bytes(payload) -> int:
    return len(json.dumps(payload, sort_keys=True,
                          separators=(",", ":")).encode("utf-8"))


def _rss_kb() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except Exception:
        return None
    return None


def _peak_rss_kb() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except Exception:
        return None
    return None


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return round(ordered[index], 3)


# ---------------------------------------------------------------------------
# synthetic local-acquisition fixtures (no production paths/config/db)
# ---------------------------------------------------------------------------
def _synthetic_words() -> dict[int, int]:
    def i32(value: int) -> tuple[int, int]:
        raw = value & 0xFFFFFFFF
        return (raw >> 16) & 0xFFFF, raw & 0xFFFF
    words: dict[int, int] = {}
    for base in (0x0400, 0x06C0, 0x0640, 0x1100, 0x1180, 0x9000, 0x0500):
        for index in range(4):
            words[base + index] = 0xFFFF
    words[0x1110] = 3
    words[0x1184], words[0x1185] = 0, 0
    for address, value in ((0x1187, 0), (0x1189, 100), (0x118B, 400)):
        high, low = i32(value)
        words[address], words[address + 1] = high, low
    words.update({
        0x0404: 2, 0x0604: 4000, 0x0605: 26, 0x0606: 10,
        0x0607: 7, 0x0608: 70, 0x0609: 99,
        0x900E: 70, 0x900F: 4000, 0x9010: 26, 0x9011: 70,
        0x9012: 70, 0x9013: 99, 0x9014: 0, 0x9015: 0,
        0x9016: 0, 0x9017: 0, 0x900B: 10033,
        0x0644: 266, 0x0645: 1333, 0x06CC: 675,
        0x6044: 1, 0x6020: 2, 0x6021: 21, 0x6022: 21,
        0x602C: 3990, 0x602D: 533, 0x602E: 1, 0x602F: 10,
    })
    return words


class BenchReadTransport:
    """Synthetic register transport; optional slow-read window for cycle tests."""

    def __init__(self, words: dict[int, int] | None = None, *,
                 slow_first: int = 0, slow_seconds: float = 0.0,
                 started_event: threading.Event | None = None):
        self.words = dict(_synthetic_words())
        if words:
            self.words.update(words)
        self.fail = False
        self.calls: list[tuple[int, int]] = []
        self.slow_first = int(slow_first)
        self.slow_seconds = float(slow_seconds)
        self.started_event = started_event
        self.disconnected = False

    def read_holding_registers(self, address: int, quantity: int) -> list[int]:
        self.calls.append((address, quantity))
        if self.started_event is not None and len(self.calls) == 1:
            self.started_event.set()
        if self.slow_first and len(self.calls) <= self.slow_first and \
                self.slow_seconds > 0:
            time.sleep(self.slow_seconds)
        if self.fail:
            raise TimeoutError("synthetic read timeout")
        return [self.words.get(address + offset, 0)
                for offset in range(quantity)]

    def disconnect(self) -> None:
        self.disconnected = True


def _write_local_config(directory: Path, **overrides) -> Path:
    token = directory / "gateway.token"
    token.write_text("synthetic-read-token\n", encoding="utf-8")
    token.chmod(0o600)
    api_token = directory / "api.token"
    api_token.write_text("synthetic-api-token\n", encoding="utf-8")
    api_token.chmod(0o600)
    settings = {
        "enabled": True,
        "device_id": "inverter_home",
        "owner_id": "bench-synthetic-owner",
        "poll_interval_s": 1.0,
        "cycle_budget_s": 0.90,
        "max_control_blocks_per_cycle": 20,
        "snapshot_max_age_s": 3.0,
        "state_interval_s": 5.0,
        "dc_bus_interval_s": 5.0,
        "mode_interval_s": 5.0,
        "battery_limits_interval_s": 5.0,
        "passive_fault_bms_interval_s": 10.0,
        "mask_refresh_s": 300.0,
        "state_dir": str(directory / "state"),
    }
    settings.update(overrides)
    lines = []
    for key, value in settings.items():
        if isinstance(value, bool):
            rendered = str(value).lower()
        elif isinstance(value, (int, float)):
            rendered = str(value)
        else:
            rendered = json.dumps(value)
        lines.append(f"{key} = {rendered}")
    lines.extend([
        "",
        "[gateway]",
        'address = "127.0.0.1"',
        "port = 8080",
        'channel = "inverter_1"',
        "slave_id = 1",
        f'token_file = "{token}"',
        "use_tls = false",
        "network_timeout_s = 4.0",
        "[api]",
        "enabled = true",
        'bind_address = "127.0.0.1"',
        "port = 28771",
        f'token_file = "{api_token}"',
        "request_timeout_s = 4.0",
        "[event_log]",
        "max_bytes = 1048576",
        "max_files = 4",
        "fsync = false",
        "[recording]",
        "enabled = false",
        'mode = "off"',
        "",
    ])
    path = directory / "local.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _make_owner(base_dir: Path, transport=None, *, clamp=None,
                overrides: dict | None = None):
    from ari_sofar.local_acquisition.config import load_local_acquisition_config
    from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
    directory = base_dir / f"owner-{uuid.uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    config = load_local_acquisition_config(
        _write_local_config(directory, **(overrides or {})))
    clock = clamp or FakeClock()
    owner = LocalAcquisitionOwner(
        config, transport=transport or BenchReadTransport(),
        clock=clock.monotonic, wall_clock=clock.wall)
    return owner, clock, directory


@contextmanager
def _tempdir(tmp_base: Path, prefix: str):
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=str(tmp_base)))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------
def metric_owner_snapshot_payload(tmp_base: Path) -> dict:
    with _tempdir(tmp_base, "a-snapshot-") as directory:
        owner, _clock, _ = _make_owner(directory)
        try:
            snapshot = owner.run_cycle()
        finally:
            owner.close()
    raw = json.dumps(snapshot, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6)
    blocks = snapshot.get("blocks") if isinstance(snapshot, dict) else {}
    blocks = blocks if isinstance(blocks, dict) else {}
    last_success_bytes = 0
    last_success_entries = 0
    for block in blocks.values():
        if isinstance(block, dict) and block.get("last_success") is not None:
            last_success_entries += 1
            last_success_bytes += _json_bytes({
                "last_success": block.get("last_success")})
    success_blocks = sum(1 for block in blocks.values()
                         if isinstance(block, dict) and block.get("outcome") == "success")
    return {
        "available": True,
        "device_id": snapshot.get("device_id"),
        "sequence": snapshot.get("sequence"),
        "block_count": len(blocks),
        "success_blocks": success_blocks,
        "uncompressed_bytes": len(raw),
        "gzip_bytes": len(compressed),
        "gzip_ratio": round(len(compressed) / max(1, len(raw)), 4),
        "last_success_entries": last_success_entries,
        "last_success_duplication_bytes": last_success_bytes,
        "last_success_duplication_fraction": round(
            last_success_bytes / max(1, len(raw)), 4),
    }


def metric_shared_snapshot_cache(tmp_base: Path) -> dict:
    from ari_sofar.local_acquisition.client import SnapshotClientError
    from ari_sofar.transport.shared_snapshot import (
        SharedSnapshotTransport, SharedSnapshotTransportError)

    block_address = 0x0480
    block_count = 62

    def make_snapshot(clock: FakeClock) -> dict:
        return {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "device_id": "inverter_home",
            "sequence": 1,
            "generated_at": _iso(clock.wall()),
            "blocks": {"ac": {
                "name": "ac", "address": block_address, "count": block_count,
                "outcome": "success", "fresh": True,
                "raw_words": [100] * block_count,
                "response_received_at": _iso(clock.wall()),
                "max_age_s": 3600.0,
                "provenance": {"source": "synthetic"},
            }},
        }

    class FakeClient:
        def __init__(self, *, slow_fetch_s: float = 0.0, fail_fetch: bool = False):
            self.clock = FakeClock()
            self.slow_fetch_s = float(slow_fetch_s)
            self.fail_fetch = bool(fail_fetch)
            self.fetches = 0
            self.reads = 0
            self.closed = False

        def fetch_snapshot(self):
            self.fetches += 1
            if self.slow_fetch_s:
                self.clock.advance(self.slow_fetch_s)
            if self.fail_fetch:
                raise SnapshotClientError(
                    "synthetic snapshot failure", category="snapshot_unavailable")
            return make_snapshot(self.clock)

        def request_read(self, address, quantity, *, timeout_s=4.0):
            self.reads += 1
            return {"request_status": "success",
                    "raw_words": [100] * quantity,
                    "response_received_at": _iso(self.clock.wall())}

        def close(self):
            self.closed = True

    def run_reads(client, reads: int = 10):
        transport = SharedSnapshotTransport(
            "127.0.0.1", port=18082, client=client,
            clock=client.clock.monotonic, wall_clock=client.clock.wall,
            snapshot_cache_ttl_s=0.5, expected_device_id="inverter_home")
        successes = 0
        failures = 0
        try:
            for _ in range(reads):
                try:
                    words = transport.read_holding_registers(block_address, 4)
                    if words == [100] * 4:
                        successes += 1
                except SharedSnapshotTransportError:
                    failures += 1
        finally:
            transport.disconnect()
        return successes, failures

    # 1) healthy cache within TTL
    cached_client = FakeClient()
    cached_ok, cached_fail = run_reads(cached_client)
    # 2) fetch completion timestamp semantics: fetch itself exceeds TTL
    slow_client = FakeClient(slow_fetch_s=0.8)
    slow_client.clock.now = 0.0
    slow_ok, slow_fail = run_reads(slow_client)
    # 3) failed-cycle fetch amplification (one acquisition cycle reads N blocks)
    failed_client = FakeClient(fail_fetch=True)
    fail_ok, fail_fail = run_reads(failed_client)
    return {
        "available": True,
        "cache_ttl_s": 0.5,
        "reads_per_cycle": 10,
        "cached_fetch_count": cached_client.fetches,
        "cached_success_reads": cached_ok,
        "slow_fetch_exceeds_ttl_fetch_count": slow_client.fetches,
        "slow_fetch_success_reads": slow_ok,
        "failed_cycle_fetch_count": failed_client.fetches,
        "failed_cycle_failed_reads": fail_fail,
        "failed_cycle_success_reads": fail_ok,
        "notes": ("slow_fetch advances synthetic monotonic clock by 0.8 s "
                  "(TTL 0.5 s) inside fetch; baseline timestamps cache before "
                  "the blocking fetch"),
    }


def metric_snapshot_latency(tmp_base: Path) -> dict:
    with _tempdir(tmp_base, "c-direct-") as directory:
        owner, _clock, _ = _make_owner(directory)
        try:
            owner.run_cycle()
            samples = []
            payload_bytes = 0
            for _ in range(20):
                started = time.perf_counter()
                snapshot = owner.snapshot()
                samples.append((time.perf_counter() - started) * 1000.0)
                payload_bytes = _json_bytes(snapshot)
        finally:
            owner.close()
    direct = {
        "direct_snapshot_median_ms": round(statistics.median(samples), 3),
        "direct_snapshot_p95_ms": _p95(samples),
        "direct_snapshot_max_ms": round(max(samples), 3),
        "direct_snapshot_bytes": payload_bytes,
    }
    with _tempdir(tmp_base, "c-cycle-") as directory:
        started_event = threading.Event()
        transport = BenchReadTransport(
            slow_first=6, slow_seconds=0.03, started_event=started_event)
        owner, clock, _ = _make_owner(directory, transport=transport)
        cycle_result = {}
        cycle_error = []

        def run_cycle():
            try:
                cycle_result["snapshot"] = owner.run_cycle()
                cycle_result["seconds"] = time.perf_counter() - cycle_started
            except BaseException as exc:  # reported, never fatal to benchmark
                cycle_error.append(f"{type(exc).__name__}: {exc}")

        try:
            cycle_started = time.perf_counter()
            thread = threading.Thread(target=run_cycle, daemon=True)
            thread.start()
            started_event.wait(2.0)
            during = []
            for _ in range(5):
                call_started = time.perf_counter()
                owner.snapshot()
                during.append((time.perf_counter() - call_started) * 1000.0)
            thread.join(10.0)
        finally:
            owner.close()
    return {
        "available": True,
        **direct,
        "snapshot_during_cycle_median_ms": round(statistics.median(during), 3),
        "snapshot_during_cycle_p95_ms": _p95(during),
        "snapshot_during_cycle_max_ms": round(max(during), 3),
        "simulated_cycle_ms": round(cycle_result.get("seconds", 0.0) * 1000.0, 3),
        "cycle_errors": cycle_error,
    }


def metric_system_log_remote(tmp_base: Path) -> dict:
    from ari_sofar.control.system_log import SystemLogService
    from ari_sofar.control import system_log as system_log_module
    from ari_sofar.ems_controller.events import EventLog
    from ari_sofar.local_acquisition import SNAPSHOT_CONTRACT
    import ari_sofar.local_acquisition.client as client_module

    with _tempdir(tmp_base, "d-syslog-") as directory:
        events_dir = directory / "events"
        clock = FakeClock()
        event_log = EventLog(events_dir, max_bytes=64 * 1024 * 1024,
                             max_files=8, fsync=False,
                             wall_clock=clock.wall,
                             monotonic_clock=clock.monotonic)
        event_count = 3000
        for index in range(event_count):
            clock.advance(0.01)
            event_log.append(
                "synthetic_acquisition_event",
                severity="info",
                details={
                    "index": index,
                    "category": "acquisition",
                    "message": f"synthetic retained remote event {index}",
                    "device_id": "inverter_home",
                    "payload": "x" * 120,
                })
        # Large EventLog read timing (baseline reads/parses every line).
        full_read_times = []
        for _ in range(5):
            started = time.perf_counter()
            rows = event_log.read(limit=1000)
            full_read_times.append((time.perf_counter() - started) * 1000.0)
        delta_read_times = []
        newest = event_log.sequence
        for _ in range(5):
            started = time.perf_counter()
            event_log.read(limit=1000, after_sequence=newest - 1)
            delta_read_times.append((time.perf_counter() - started) * 1000.0)

        calls: list[dict] = []
        payload_bytes: list[int] = []
        event_counts: list[int] = []

        class FakeEventsClient:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_events(self, **kwargs):
                calls.append(dict(kwargs))
                limit = int(kwargs.get("limit", 1000))
                after = kwargs.get("after_sequence")
                if after is None:
                    after = kwargs.get("after")
                if after is None:
                    after = kwargs.get("since_sequence")
                before = kwargs.get("before_sequence")
                newest_first = bool(kwargs.get("newest_first", False))
                rows = event_log.read(
                    limit=limit, after_sequence=after,
                    before_sequence=before, newest_first=newest_first)
                payload = {
                    "contract": SNAPSHOT_CONTRACT,
                    "read_only": True,
                    "count": len(rows),
                    "events": rows,
                    "storage_bytes": event_log.storage_bytes(),
                    "retained_cursor": {
                        "after_sequence": after,
                        "before_sequence": before,
                        "newest_first": newest_first,
                        "bounded_limit": limit,
                    },
                }
                encoded = json.dumps(payload, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")
                payload_bytes.append(len(encoded))
                event_counts.append(len(rows))
                return payload

            def close(self):
                pass

        token = directory / "events.token"
        token.write_text("synthetic-token\n", encoding="utf-8")
        token.chmod(0o600)
        device = SimpleNamespace(
            id="inverter_home", name="ARI synthetic",
            transport="shared_snapshot", enabled=True,
            address="127.0.0.1", port=18082, use_tls=False, ca_file=None,
            token_file=str(token), network_timeout_s=4.0, interfaces=(),
            active_interface=None)
        runtime = SimpleNamespace(
            settings=SimpleNamespace(devices=(device,)),
            ems_controller_proxy=None,
            system_log_subscribers=set())
        db_path = directory / "system-log.sqlite"
        service = SystemLogService(db_path, max_size_mb=50)
        original_client = client_module.SnapshotClient
        client_module.SnapshotClient = FakeEventsClient
        try:
            events1 = service.poll_remote_events(runtime, force=True)
            calls_after_first = len(calls)
            bytes_after_first = len(payload_bytes)
            # Expire the legacy remote cache entry without waiting 2 s real
            # time (synthetic poll cadence is 5 s; force bypasses subscriber
            # interval checks for both baseline and candidate trees).
            for entry in getattr(service, "_remote_cache", {}).values():
                if isinstance(entry, dict) and "mono" in entry:
                    entry["mono"] = 0.0
            events2 = service.poll_remote_events(runtime, force=True)
        finally:
            client_module.SnapshotClient = original_client
            try:
                service.close()
            except Exception:
                pass
        first_poll_bytes = sum(payload_bytes[:calls_after_first])
        second_poll_bytes = sum(payload_bytes[calls_after_first:])
        second_calls = calls[calls_after_first:]
        cursor_used = any(
            any(call.get(key) is not None
                for key in ("after_sequence", "after", "since_sequence", "cursor"))
            for call in second_calls)
    return {
        "available": True,
        "synthetic_events": event_count,
        "large_event_log_read_median_ms": round(statistics.median(full_read_times), 3),
        "large_event_log_read_max_ms": round(max(full_read_times), 3),
        "large_event_log_delta_read_median_ms": round(
            statistics.median(delta_read_times), 3),
        "first_poll_calls": calls_after_first,
        "first_poll_payload_bytes": first_poll_bytes,
        "first_poll_event_count": sum(event_counts[:bytes_after_first]),
        "second_poll_calls": len(second_calls),
        "second_poll_payload_bytes": second_poll_bytes,
        "second_poll_event_count": sum(event_counts[bytes_after_first:]),
        "second_poll_cursor_used": bool(cursor_used),
        "second_poll_events_returned": len(events2),
        "first_poll_projected_events": len(events1),
    }


def _synthetic_lab_device():
    """Construct a device without reading any config file or production path."""
    from ari_sofar.devices import Device
    return Device(
        id="inverter_lab", name="Bench synthetic laboratory",
        logger_serial=0, transport="solarman_v5", address="192.0.2.10",
        port=8899, slave_id=1, poll_interval=1.0, enabled=True,
        catalogue="sofar_hyd_g3")


def metric_persistent_history(tmp_base: Path, source_root: Path) -> dict:
    from ari_sofar.acquisition import acquire_cycle
    from ari_sofar.catalogue import load_catalogue
    from ari_sofar.storage import Store
    from ari_sofar.web.queries import EvidenceQueries

    with _tempdir(tmp_base, "e-history-") as directory:
        database = directory / "synthetic-history.sqlite"
        device = _synthetic_lab_device()
        catalogue = load_catalogue(source_root / "registers/sofar_hyd_g3.toml")
        store = Store(database)
        try:
            transport = BenchReadTransport()
            cycles = 80
            for _ in range(cycles):
                acquire_cycle(device, transport, catalogue, store)
        finally:
            store.close()
        queries = EvidenceQueries(str(database))
        now = datetime.now(timezone.utc)
        start = _iso(now - timedelta(hours=2))
        end = _iso(now + timedelta(hours=1))
        channel = "inverter_active_power_l1"
        full = queries.series(device.id, channel, start, end, limit=500)
        samples = list(full.get("samples") or [])
        full_bytes = _json_bytes(full)
        incremental_bytes = None
        incremental_samples = None
        if len(samples) >= 2:
            cursor = samples[-2].get("measurement_id")
            incremental = queries.series(
                device.id, channel, start, end, limit=500, after=cursor)
            incremental_bytes = _json_bytes(incremental)
            incremental_samples = len(incremental.get("samples") or [])
        return {
            "available": True,
            "cycles_written": cycles,
            "channel": channel,
            "full_refresh_samples": len(samples),
            "full_refresh_payload_bytes": full_bytes,
            "incremental_refresh_samples": incremental_samples,
            "incremental_refresh_payload_bytes": incremental_bytes,
            "cursor_supported": ("newest_id" in full or "next_cursor" in full),
            "payload_reduction_ratio": (
                round(full_bytes / incremental_bytes, 2)
                if incremental_bytes else None),
        }


_VIEWER_RSS_CHILD_CODE = r"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from datetime import datetime, timedelta, timezone


def rss_kb():
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmRSS:'):
                return int(line.split()[1])
    except Exception:
        return None
    return None


def peak_rss_kb():
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmHWM:'):
                return int(line.split()[1])
    except Exception:
        return None
    return None


def main():
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.acquisition import acquire_cycle
    from ari_sofar.catalogue import load_catalogue
    from ari_sofar.devices import Device, Settings
    from ari_sofar.storage import Store
    from ari_sofar.web.application import create_app
    import ari_sofar as ari_sofar_module

    source_root = Path(os.environ['BENCH_SOURCE_ROOT'])
    tmp = Path(tempfile.mkdtemp(prefix='viewer-rss-', dir=os.environ.get('TMPDIR')))
    try:
        database = tmp / 'synthetic-viewer.sqlite'
        device = Device(
            id='inverter_lab', name='Bench synthetic laboratory',
            logger_serial=0, transport='solarman_v5', address='192.0.2.10',
            port=8899, slave_id=1, poll_interval=1.0, enabled=True,
            catalogue='sofar_hyd_g3')
        catalogue = load_catalogue(source_root / 'registers/sofar_hyd_g3.toml')
        store = Store(database)
        try:
            class Transport:
                def read_holding_registers(self, address, count):
                    words = [0] * count
                    if address == 0x0480:
                        words[:4] = [0xFFFF] * 4
                    return words
                def disconnect(self):
                    pass
            for _ in range(60):
                acquire_cycle(device, Transport(), catalogue, store)
        finally:
            store.close()
        current_settings = Settings(str(database), '', (device,))
        start = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        latest_path = f'/api/v1/devices/{device.id}/latest'
        history_path = f'/api/v1/devices/{device.id}/history'
        params = {'channel': 'inverter_active_power_l1', 'start': start,
                  'end': end, 'limit': '100'}

        async def workload():
            app = create_app(current_settings, {device.id: catalogue},
                             str(database), start_workers=False)
            response_sizes = []
            batch_rss = []
            async with TestClient(TestServer(app)) as client:
                for _ in range(10):
                    response = await client.get(latest_path)
                    response_sizes.append(len(await response.read()))
                warm_rss = rss_kb()
                for _batch in range(8):
                    for _ in range(5):
                        response = await client.get(latest_path)
                        response_sizes.append(len(await response.read()))
                        response = await client.get(history_path, params=params)
                        response_sizes.append(len(await response.read()))
                    batch_rss.append(rss_kb())
            return {
                'warm_rss_kb': warm_rss,
                'final_rss_kb': batch_rss[-1],
                'peak_rss_kb': peak_rss_kb(),
                'growth_kb': (batch_rss[-1] - warm_rss
                              if warm_rss is not None and batch_rss[-1] is not None
                              else None),
                'plateau_delta_kb': (batch_rss[-1] - batch_rss[-2]
                                     if len(batch_rss) >= 2 else None),
                'batch_rss_kb': batch_rss,
                'total_requests': 10 + 8 * 10,
                'avg_response_bytes': round(sum(response_sizes) / max(1, len(response_sizes)), 1),
                'max_response_bytes': max(response_sizes) if response_sizes else 0,
                'source_module_file': str(getattr(ari_sofar_module, '__file__', '')),
            }

        result = asyncio.run(workload())
        print(json.dumps(result, sort_keys=True))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    main()
"""


def metric_viewer_rss(source_root: Path, tmp_base: Path) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(source_root / "src") + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["BENCH_SOURCE_ROOT"] = str(source_root)
    env["TMPDIR"] = str(tmp_base)
    try:
        result = subprocess.run(
            [sys.executable, "-c", _VIEWER_RSS_CHILD_CODE],
            capture_output=True, text=True, timeout=180, env=env)
    except subprocess.TimeoutExpired:
        return {"available": False, "error": "viewer RSS child timed out"}
    if result.returncode != 0:
        return {"available": False,
                "error": f"child exited {result.returncode}",
                "stderr_tail": result.stderr[-1000:]}
    try:
        output = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"available": False, "error": "invalid child JSON",
                "stdout_tail": result.stdout[-500:],
                "stderr_tail": result.stderr[-500:]}
    output["available"] = True
    return output


# ---- g) Modbus RTU thread creation + gateway INFO logging ------------------
def _crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _fc03_frame(words, *, slave=1, function=3, byte_count=None) -> bytes:
    data = b"".join(int(word).to_bytes(2, "big") for word in words)
    count = len(data) if byte_count is None else byte_count
    body = bytes((slave, function, count)) + data
    return body + _crc16_modbus(body).to_bytes(2, "little")


class BenchSerial:
    def __init__(self, **kwargs):
        self.kwargs = dict(kwargs)
        self.timeout = kwargs.get("timeout", 1.0)
        self.write_timeout = kwargs.get("write_timeout", 1.0)
        self.rx = bytearray()
        self.writes: list[bytes] = []
        self.close_count = 0
        self.mode = "normal"
        self.words = dict(_synthetic_words())

    @property
    def in_waiting(self):
        return len(self.rx)

    def write(self, data):
        request = bytes(data)
        self.writes.append(request)
        if self.mode == "silent":
            return len(request)
        if len(request) >= 8 and request[1] == 0x03:
            address = int.from_bytes(request[2:4], "big")
            quantity = int.from_bytes(request[4:6], "big")
            words = [self.words.get(address + offset, 0)
                     for offset in range(quantity)]
            if self.mode == "malformed":
                good = _fc03_frame(words, slave=request[0])
                self.rx.extend(good[:-1] + bytes((good[-1] ^ 0xFF,)))
            else:
                self.rx.extend(_fc03_frame(words, slave=request[0]))
        return len(request)

    def flush(self):
        pass

    def read(self, size):
        if not self.rx:
            return b""
        take = min(size, len(self.rx))
        result = bytes(self.rx[:take])
        del self.rx[:take]
        return result

    def close(self):
        self.close_count += 1

    def cancel_read(self):
        pass


def metric_modbus_threads(tmp_base: Path) -> dict:
    from ari_sofar.transport.modbus_rtu import (
        ModbusRtuTransport, reset_channel_timing_for_tests)
    import ari_sofar.transport.modbus_rtu as modbus_rtu_module

    reset_channel_timing_for_tests()
    fake = BenchSerial()
    path = f"/dev/fake-bench-rtu-{uuid.uuid4().hex}"
    transport = ModbusRtuTransport(
        path, serial_factory=lambda **kwargs: fake,
        serial_timeout_s=0.05)
    transactions = 50

    def reset_gap():
        runtime = transport._runtime
        with modbus_rtu_module._runtime_guard:
            runtime.last_completion = None
            runtime.last_failure = None

    real_start = threading.Thread.start
    started: list[str] = []
    peak_extra = 0
    baseline_threads = {thread.ident for thread in threading.enumerate()}

    def counting_start(self):
        started.append(self.name)
        return real_start(self)

    try:
        reset_gap()
        transport.read_holding_registers(0x0404, 4)
        baseline_threads = {thread.ident for thread in threading.enumerate()}
        threading.Thread.start = counting_start
        for _ in range(transactions):
            reset_gap()
            transport.read_holding_registers(0x0404, 4)
            extra = sum(1 for thread in threading.enumerate()
                        if thread.ident not in baseline_threads)
            peak_extra = max(peak_extra, extra)
        transport.disconnect()
        workers_after_disconnect = [
            thread.name for thread in threading.enumerate()
            if thread.name.startswith("modbus-rtu-") and thread.is_alive()]
    finally:
        threading.Thread.start = real_start
        try:
            transport.disconnect()
        except Exception:
            pass
        reset_channel_timing_for_tests()
    return {
        "available": True,
        "synthetic_transactions": transactions,
        "thread_starts_total": len(started),
        "thread_starts_per_transaction": round(len(started) / transactions, 3),
        "peak_extra_live_threads": peak_extra,
        "workers_alive_after_disconnect": workers_after_disconnect,
    }


def metric_gateway_logs(tmp_base: Path) -> dict:
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.gateway.config import (
        GatewayAllowInterval, GatewayChannelConfig, GatewayConfig,
        GatewayServerConfig)
    from ari_sofar.gateway.protocol import PROTOCOL_VERSION, READ_ENDPOINT
    from ari_sofar.gateway.server import create_gateway_app
    from ari_sofar.transport.modbus_rtu import reset_channel_timing_for_tests

    with _tempdir(tmp_base, "g-gateway-") as directory:
        token = "bench-synthetic-gateway-token"
        token_path = directory / "gateway.token"
        token_path.write_text(token + "\n", encoding="utf-8")
        token_path.chmod(0o600)
        path = f"/dev/fake-bench-gateway-{uuid.uuid4().hex}"
        channel = GatewayChannelConfig(
            id="inverter_1", serial_path=path, slave_ids=(1,),
            allowlist=(GatewayAllowInterval(1, 0x0400, 128),),
            serial_timeout_s=0.05, serial_min_gap_ms=20.0,
            recovery_window_s=0.1)
        config = GatewayConfig(
            server=GatewayServerConfig(
                bind_address="127.0.0.1", port=0,
                protocol_version=PROTOCOL_VERSION,
                token_file=str(token_path),
                allowed_clients=("127.0.0.1/32", "::1/128"),
                max_request_bytes=4096, max_concurrent_requests=8,
                rate_limit_per_second=1000.0, rate_limit_burst=1000,
                channel_wait_timeout_s=0.0, request_timeout_s=4.0,
                duplicate_cache_ttl_s=60.0, duplicate_cache_max_entries=256),
            channels={"inverter_1": channel})
        fake = BenchSerial()
        factory = lambda **kwargs: fake
        logger = logging.getLogger("ari_sofar.gateway")
        records: list[tuple[int, str]] = []

        class Handler(logging.Handler):
            def emit(self, record):
                records.append((record.levelno, record.getMessage()))

        handler = Handler()
        handler.setLevel(logging.DEBUG)
        previous_level = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)
        requests = 10
        statuses: list[tuple[int, object]] = []

        async def run():
            app = create_gateway_app(
                config, token=token,
                serial_factories={"inverter_1": factory})
            async with TestClient(TestServer(app)) as client:
                for index in range(requests):
                    response = await client.post(
                        READ_ENDPOINT,
                        json={"protocol": PROTOCOL_VERSION,
                              "request_id": f"bench-log-{index}",
                              "channel": "inverter_1", "slave_id": 1,
                              "register_address": 0x0404, "quantity": 4},
                        headers={"Authorization": f"Bearer {token}"})
                    body = await response.json()
                    statuses.append((response.status,
                                     body.get("request_status")))

        try:
            asyncio.run(run())
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)
            reset_channel_timing_for_tests(path)
    done_records = [(level, message) for level, message in records
                    if "event=gateway_request_done" in message]
    return {
        "available": True,
        "synthetic_requests": requests,
        "successful_requests": sum(1 for status, outcome in statuses
                                   if status == 200 and outcome == "success"),
        "request_done_info_records": sum(
            1 for level, _ in done_records if level >= logging.INFO),
        "request_done_debug_records": sum(
            1 for level, _ in done_records if level == logging.DEBUG),
        "info_or_higher_records_total": sum(
            1 for level, _ in records if level >= logging.INFO),
        "warning_or_higher_records_total": sum(
            1 for level, _ in records if level >= logging.WARNING),
    }


def metric_slow_fsync_ownership(tmp_base: Path) -> dict:
    import ari_sofar.local_acquisition.ownership as ownership_module

    with _tempdir(tmp_base, "h-fsync-") as directory:
        owner, _clock, _ = _make_owner(directory)
        counts = {"status": 0, "current": 0, "ensure_local": 0,
                  "allows_local_acquisition": 0}
        originals = {}
        for name in counts:
            original = getattr(owner.ownership, name)
            originals[name] = original

            def make_wrapper(method_name, method):
                def wrapper(*args, **kwargs):
                    counts[method_name] += 1
                    return method(*args, **kwargs)
                return wrapper
            setattr(owner.ownership, name,
                    make_wrapper(name, original))
        real_fsync = os.fsync
        fsync_calls = 0
        fsync_sleep_s = 0.2

        def slow_fsync(fd):
            nonlocal fsync_calls
            fsync_calls += 1
            time.sleep(fsync_sleep_s)
            return real_fsync(fd)

        try:
            started = time.perf_counter()
            os.fsync = slow_fsync
            owner.run_cycle()
            elapsed_ms = (time.perf_counter() - started) * 1000.0
        finally:
            os.fsync = real_fsync
            for name, method in originals.items():
                try:
                    setattr(owner.ownership, name, method)
                except Exception:
                    pass
            owner.close()
    total_checks = sum(counts.values())
    return {
        "available": True,
        "simulated_fsync_delay_s": fsync_sleep_s,
        "simulated_fsync_calls": fsync_calls,
        "simulated_fsync_delay_contribution_ms": round(
            fsync_calls * fsync_sleep_s * 1000.0, 3),
        "cycle_ms": round(elapsed_ms, 3),
        "ownership_method_calls": dict(counts),
        "ownership_checks_total": total_checks,
        "ownership_status_calls": counts["status"],
        "ownership_allows_calls": counts["allows_local_acquisition"],
        "ownership_ensure_local_calls": counts["ensure_local"],
    }


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------
def _run_metric(name: str, fn) -> dict:
    started = time.perf_counter()
    try:
        result = fn()
        if not isinstance(result, dict):
            result = {"available": True, "value": result}
        result.setdefault("available", True)
    except Exception as exc:  # keep other metrics measurable on partial trees
        result = {"available": False,
                  "error": f"{type(exc).__name__}: {exc}"}
    result["duration_s"] = round(time.perf_counter() - started, 3)
    return result


def _summary_lines(results: dict) -> list[str]:
    lines = []
    for name, payload in results.items():
        if not payload.get("available"):
            lines.append(f"{name}: UNAVAILABLE ({payload.get('error')})")
            continue
        scalar_parts = []
        for key, value in payload.items():
            if key in ("available", "duration_s"):
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                scalar_parts.append(f"{key}={value}")
        lines.append(f"{name}: " + ", ".join(scalar_parts))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Phase 8.2C offline synthetic resource benchmarks")
    parser.add_argument("--source-root", default=str(ROOT_DEFAULT),
                        help="Repository tree whose src/ari_sofar is imported")
    parser.add_argument("--output", help="Write JSON results to this path")
    parser.add_argument("--json-only", action="store_true",
                        help="Print only JSON (no readable summary)")
    parser.add_argument("--tmp-dir", default=None,
                        help="Isolated temporary directory root")
    args = parser.parse_args(argv)

    source_root = Path(args.source_root).expanduser().resolve()
    if not (source_root / "src" / "ari_sofar").is_dir():
        parser.error(f"source root has no src/ari_sofar: {source_root}")
    # Ensure the selected tree wins over the editable/current install.
    sys.path.insert(0, str(source_root / "src"))
    for key in list(sys.modules):
        if key == "ari_sofar" or key.startswith("ari_sofar."):
            del sys.modules[key]

    tmp_root = Path(args.tmp_dir or os.environ.get("TMPDIR") or "/tmp/opencode/tmp")
    tmp_root.mkdir(parents=True, exist_ok=True)
    # Respect explicit --tmp-dir/TMPDIR for all temporary files.
    os.environ["TMPDIR"] = str(tmp_root)
    tempfile.tempdir = str(tmp_root)

    import ari_sofar
    module_file = str(getattr(ari_sofar, "__file__", ""))
    results = {
        "a_owner_snapshot_payload": _run_metric(
            "a_owner_snapshot_payload",
            lambda: metric_owner_snapshot_payload(tmp_root)),
        "b_shared_snapshot_cache": _run_metric(
            "b_shared_snapshot_cache",
            lambda: metric_shared_snapshot_cache(tmp_root)),
        "c_snapshot_latency": _run_metric(
            "c_snapshot_latency",
            lambda: metric_snapshot_latency(tmp_root)),
        "d_system_log_remote": _run_metric(
            "d_system_log_remote",
            lambda: metric_system_log_remote(tmp_root)),
        "e_persistent_history": _run_metric(
            "e_persistent_history",
            lambda: metric_persistent_history(tmp_root, source_root)),
        "f_viewer_repeated_request_rss": _run_metric(
            "f_viewer_repeated_request_rss",
            lambda: metric_viewer_rss(source_root, tmp_root)),
        "g_modbus_threads": _run_metric(
            "g_modbus_threads",
            lambda: metric_modbus_threads(tmp_root)),
        "g_gateway_info_logs": _run_metric(
            "g_gateway_info_logs",
            lambda: metric_gateway_logs(tmp_root)),
        "h_slow_fsync_ownership": _run_metric(
            "h_slow_fsync_ownership",
            lambda: metric_slow_fsync_ownership(tmp_root)),
    }
    output = {
        "schema": "ari_sofar_bench_phase8_2c_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "source_module_file": module_file,
        "python": sys.version.split()[0],
        "metrics": results,
        "limitations": [
            "All measurements are offline synthetic fixtures; no production config, databases, services, serial ports, inverters or production gateways were accessed.",
            "Metrics for NET-01..NET-04/ACQ-01/ACQ-02/RES-01/RES-03 depend on other workstreams and are measured against whichever candidate tree is selected; unavailable/unchanged values are reported as such.",
            "Gateway logging benchmark uses an isolated synthetic loopback aiohttp TestServer fixture only.",
            "Viewer RSS benchmark runs in an isolated subprocess on a synthetic temporary database; RSS is process RSS (VmRSS/VmHWM), not a 24 h soak.",
            "Slow-fsync metric simulates 200 ms per os.fsync call; it is not target-hardware flash characterization.",
        ],
    }
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(output, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
    if args.json_only:
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        print(f"Source root: {source_root}")
        print(f"Imported ari_sofar: {module_file}")
        for line in _summary_lines(results):
            print(line)
        if args.output:
            print(f"JSON: {Path(args.output).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
