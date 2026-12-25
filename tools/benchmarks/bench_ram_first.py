#!/usr/bin/env python3
"""Synthetic before/after benchmark for the RAM-first storage architecture.

Each mode runs in an isolated child process with temporary state under the
system temp directory. No production database/config, serial port, gateway,
inverter or network endpoint is opened.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class FakeClock:
    def __init__(self):
        from datetime import datetime, timedelta, timezone
        self.now = 0.0
        self.base = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        self._td = timedelta

    def monotonic(self):
        return self.now

    def wall(self):
        return self.base + self._td(seconds=self.now)

    def advance(self, seconds):
        self.now += seconds


class FakeTransport:
    def __init__(self):
        self.calls = 0
        self.words = {address: 0 for address in range(0x0400, 0x1300)}
        for base in (0x0400, 0x0640, 0x1100, 0x1180, 0x9000, 0x0500):
            for offset in range(4):
                self.words[base + offset] = 0xFFFF
        self.words.update({
            0x1110: 3, 0x1184: 0, 0x1185: 0,
            0x1187: 0, 0x1188: 0, 0x1189: 0, 0x118A: 100,
            0x118B: 0, 0x118C: 400,
            0x0404: 2, 0x0604: 4000, 0x0605: 26, 0x0606: 10,
            0x0607: 7, 0x0608: 70, 0x0609: 99,
            0x900E: 70, 0x900F: 4000, 0x9010: 26, 0x9011: 70,
            0x9012: 70, 0x9013: 99, 0x9014: 0, 0x9015: 0,
            0x9016: 0, 0x9017: 0, 0x900B: 10033,
            0x0644: 266, 0x0645: 1333, 0x06CC: 675,
        })

    def read_holding_registers(self, address, quantity):
        self.calls += 1
        return [self.words.get(address + index, 0) for index in range(quantity)]

    def disconnect(self):
        pass


def _write_owner_config(tmp_path: Path, mode: str) -> Path:
    for name in ("gateway.token", "api.token"):
        path = tmp_path / name
        path.write_text("synthetic-token")
        path.chmod(0o600)
    path = tmp_path / "local.toml"
    path.write_text(f'''enabled = true
device_id = "inverter_home"
owner_id = "benchmark-owner"
poll_interval_s = 1.0
cycle_budget_s = 0.90
max_control_blocks_per_cycle = 20
snapshot_max_age_s = 3.0
state_interval_s = 5.0
dc_bus_interval_s = 5.0
mode_interval_s = 5.0
battery_limits_interval_s = 5.0
passive_fault_bms_interval_s = 10.0
mask_refresh_s = 300.0
state_dir = "{tmp_path / 'state'}"

[gateway]
address = "127.0.0.1"
port = 8080
channel = "inverter_1"
slave_id = 1
token_file = "{tmp_path / 'gateway.token'}"
use_tls = false
network_timeout_s = 4.0

[api]
enabled = false
bind_address = "127.0.0.1"
port = 18082
token_file = "{tmp_path / 'api.token'}"

[event_log]
max_bytes = 1048576
max_files = 4
fsync = false

[recording]
enabled = true
mode = "{mode}"
history_seconds = 900.0
minute_retention_days = 7
hour_retention_days = 730
day_retention_days = 3650
retention_hours = 48.0
max_rows = 4000000
prune_interval_s = 60.0
''', encoding="utf-8")
    return path


def _write_proc() -> dict[str, int]:
    values = {"wchar": 0, "write_bytes": 0}
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in values:
                values[key] = int(value.strip())
    except (OSError, ValueError):
        pass
    return values


def _rss_kib() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _duration(ms: list[float]) -> dict[str, float]:
    values = sorted(ms)
    return {
        "avg_ms": round(statistics.mean(values), 3),
        "p50_ms": round(values[len(values) // 2], 3),
        "p95_ms": round(values[min(len(values) - 1,
                                  int(len(values) * 0.95))], 3),
        "max_ms": round(max(values), 3),
    }


def _state_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def run_owner(mode: str) -> dict:
    from ari_sofar.local_acquisition.config import load_local_acquisition_config
    from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner

    with tempfile.TemporaryDirectory(prefix="ari-ram-first-") as tmp:
        tmp_path = Path(tmp)
        config = load_local_acquisition_config(_write_owner_config(tmp_path, mode))
        clock = FakeClock()
        owner = LocalAcquisitionOwner(
            config, transport=FakeTransport(), clock=clock.monotonic,
            wall_clock=clock.wall)
        try:
            owner.run_cycle()  # warm caches/schema
            writes_before = _write_proc()
            cpu_before = time.process_time()
            latencies = []
            for _ in range(120):
                clock.advance(1.0)
                start = time.perf_counter()
                owner.run_cycle()
                latencies.append((time.perf_counter() - start) * 1000.0)
            flush_start = time.perf_counter()
            if owner.runtime is not None:
                owner.runtime.flush(timeout=5.0)
            flush_ms = (time.perf_counter() - flush_start) * 1000.0
            cpu_ms = (time.process_time() - cpu_before) * 1000.0
            writes_after = _write_proc()
            writes = writes_after["wchar"] - writes_before["wchar"]
            history_times = []
            for _ in range(100):
                start = time.perf_counter()
                owner.history(
                    start=(clock.wall() - __import__("datetime").timedelta(seconds=600)).isoformat(),
                    end=clock.wall().isoformat(),
                    channels=["battery1_power", "battery1_soc",
                              "integrated_battery_charge_wh"],
                    limit=2000)
                history_times.append((time.perf_counter() - start) * 1000.0)
            status = owner.recording_status()
            result = {
                "mode": mode,
                "cycles": 120,
                "acquisition_latency": _duration(latencies),
                "cpu_ms": round(cpu_ms, 2),
                "rss_kib": _rss_kib(),
                "disk_write_bytes": writes,
                "storage_write_bytes": writes_after["write_bytes"] - writes_before["write_bytes"],
                "flush_ms": round(flush_ms, 2),
                "state_bytes": _state_bytes(tmp_path / "state"),
                "history_query": _duration(history_times),
                "summary_rows": (status.get("summaries") or {}).get(
                    "measurement_rows", 0),
                "legacy_rows": status.get("measurement_rows", 0),
                "mode_status": status.get("mode"),
            }
            return result
        finally:
            owner.close()


def run_workstation(persist_history: bool) -> dict:
    from ari_sofar.acquisition import acquire_cycle
    from ari_sofar.catalogue import load_catalogue
    from ari_sofar.devices import Device
    from ari_sofar.storage import Store
    from ari_sofar.transport.shared_snapshot import SharedSnapshotTransport
    from ari_sofar.web.queries import EvidenceQueries
    from ari_sofar.web.snapshot_views import snapshot_to_latest

    # Build one synthetic snapshot through the owner once.
    from ari_sofar.local_acquisition.config import load_local_acquisition_config
    from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
    with tempfile.TemporaryDirectory(prefix="ari-ram-first-ws-") as tmp:
        tmp_path = Path(tmp)
        snap_dir = tmp_path / "snap"
        snap_dir.mkdir()
        clock = FakeClock()
        snapshot_owner = LocalAcquisitionOwner(
            load_local_acquisition_config(
                _write_owner_config(snap_dir, "summaries")),
            transport=FakeTransport(), clock=clock.monotonic,
            wall_clock=clock.wall)
        try:
            snapshot = snapshot_owner.run_cycle()
        finally:
            snapshot_owner.close()
        template = snapshot
        class FakeClient:
            def fetch_snapshot(self):
                return template
            def request_read(self, *args, **kwargs):
                return {"request_status": "failure",
                        "error_category": "not_requested"}
            def close(self):
                pass
        shared = SharedSnapshotTransport(
            "127.0.0.1", port=18082, client=FakeClient(),
            expected_device_id="inverter_home", clock=clock.monotonic,
            wall_clock=clock.wall, snapshot_cache_ttl_s=0.0)
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082,
            token_file=str(tmp_path / "api.token"), use_tls=False,
            enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        database = tmp_path / "workstation.sqlite"
        store = Store(database, history_enabled=persist_history)
        try:
            writes_before = _write_proc()
            cpu_before = time.process_time()
            latencies = []
            for _ in range(120):
                clock.advance(1.0)
                start = time.perf_counter()
                acquire_cycle(device, shared, catalogue, store)
                latencies.append((time.perf_counter() - start) * 1000.0)
            cpu_ms = (time.process_time() - cpu_before) * 1000.0
            writes_after = _write_proc()
            writes = writes_after["wchar"] - writes_before["wchar"]
            db_bytes = sum(
                (Path(str(database) + suffix)).stat().st_size
                for suffix in ("", "-wal", "-shm")
                if Path(str(database) + suffix).is_file())
            counts = {table: store.db.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("cycles", "blocks", "measurements")}
            queries = EvidenceQueries(database)
            viewer_times = []
            for _ in range(100):
                start = time.perf_counter()
                if persist_history:
                    queries.latest("inverter_home")
                else:
                    snapshot_to_latest(template, device, catalogue)
                viewer_times.append((time.perf_counter() - start) * 1000.0)
            return {
                "mode": "workstation-legacy" if persist_history else "workstation-ram-first",
                "cycles": 120,
                "acquisition_latency": _duration(latencies),
                "cpu_ms": round(cpu_ms, 2),
                "rss_kib": _rss_kib(),
                "disk_write_bytes": writes,
                "storage_write_bytes": writes_after["write_bytes"] - writes_before["write_bytes"],
                "database_bytes": db_bytes,
                "rows": counts,
                "viewer_latest": _duration(viewer_times),
            }
        finally:
            store.close()
            shared.disconnect()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    modes = ("owner-legacy", "owner-ram", "workstation-legacy", "workstation-ram")
    if argv and argv[0] in modes:
        mode = argv[0]
        if mode == "owner-legacy":
            result = run_owner("legacy")
        elif mode == "owner-ram":
            result = run_owner("summaries")
        elif mode == "workstation-legacy":
            result = run_workstation(True)
        else:
            result = run_workstation(False)
        print(json.dumps(result, sort_keys=True))
        return 0
    results = []
    for mode in modes:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), mode],
            check=True, capture_output=True, text=True)
        results.append(json.loads(process.stdout.strip().splitlines()[-1]))
    print(json.dumps({"results": results}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
