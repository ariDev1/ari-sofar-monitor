#!/usr/bin/env python3
"""Isolated Phase 10B memory workload and allocation investigation.

Runs synthetic Viewer fixtures only; never opens production hardware,
services, databases or configuration. Supports concurrent HTTP bursts or
direct serialization peak measurement.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gc
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import time
import tracemalloc
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))


def _status(pid: int, key: str) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith(key + ":"):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _memory() -> dict:
    pid = os.getpid()
    fds = []
    try:
        fds = list(Path(f"/proc/{pid}/fd").iterdir())
    except OSError:
        pass
    sqlite_fds = 0
    for fd in fds:
        try:
            if "sqlite" in os.readlink(fd):
                sqlite_fds += 1
        except OSError:
            pass
    counts = {}
    if gc.isenabled() is not None:
        for obj in gc.get_objects():
            name = type(obj).__name__
            if name in ("dict", "list", "tuple", "str", "bytes", "Frame"):
                counts[name] = counts.get(name, 0) + 1
    return {
        "rss_kb": _status(pid, "VmRSS") or 0,
        "rss_anon_kb": _status(pid, "RssAnon") or 0,
        "rss_file_kb": _status(pid, "RssFile") or 0,
        "hwm_kb": _status(pid, "VmHWM") or 0,
        "threads": len(list(Path(f"/proc/{pid}/task").iterdir()))
        if Path(f"/proc/{pid}/task").is_dir() else None,
        "fds": len(fds),
        "sqlite_fds": sqlite_fds,
        "allocated_blocks": sys.getallocatedblocks(),
        "gc_count": list(gc.get_count()),
        "gc_stats": gc.get_stats(),
        "object_counts": counts,
    }


def _get(url: str) -> tuple[int, int, float]:
    started = time.perf_counter()
    with urllib.request.urlopen(url, timeout=15) as response:
        body = response.read()
        return response.status, len(body), (time.perf_counter() - started) * 1000


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="memory")
    parser.add_argument("--mode", choices=("burst", "serialization"), default="burst")
    parser.add_argument("--clients", type=int, default=6)
    parser.add_argument("--requests-per-client", type=int, default=40)
    parser.add_argument("--view", choices=("full", "summary"), default="full")
    parser.add_argument("--tracemalloc", action="store_true")
    parser.add_argument("--output")
    args = parser.parse_args()
    Path("/tmp/opencode").mkdir(parents=True, exist_ok=True)
    result = {
        "label": args.label,
        "mode": args.mode,
        "view": args.view,
        "clients": args.clients,
        "requests_per_client": args.requests_per_client,
        "env": {
            "MALLOC_ARENA_MAX": os.environ.get("MALLOC_ARENA_MAX"),
            "MALLOC_TRIM_THRESHOLD_": os.environ.get("MALLOC_TRIM_THRESHOLD_"),
            "python": sys.version,
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
        },
    }
    if args.tracemalloc:
        tracemalloc.start(5)
    with tempfile.TemporaryDirectory(prefix="ari-phase10-memory-",
                                     dir="/tmp/opencode") as tmp:
        from test_interactive_control_browser import _start_control_service
        service = _start_control_service(Path(tmp))
        try:
            base = service["url"].rstrip("/")
            path = f"{base}/api/v1/ems/devices/inverter_home/control"
            if args.view == "summary":
                path += "?view=summary"
            # Warm up imports, synthetic DB, and one serialization.
            for _ in range(2):
                _get(path)
            gc.collect()
            result["before"] = _memory()
            if args.mode == "serialization":
                manager = service["manager"]
                home = service["home"]
                payloads = []
                tracemalloc.reset_peak()
                started = time.perf_counter()
                for _ in range(args.requests_per_client):
                    if args.view == "summary":
                        state = manager.state(home.id, summary=True)
                    else:
                        state = manager.state(home.id)
                    encoded = json.dumps(state, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")
                    payloads.append(len(encoded))
                elapsed = time.perf_counter() - started
                current, peak = tracemalloc.get_traced_memory()
                # Release explicit payload references and observe GC.
                last_bytes = payloads[-1] if payloads else 0
                payloads = None
                gc.collect()
                result["serialization"] = {
                    "iterations": args.requests_per_client,
                    "bytes_last": last_bytes,
                    "elapsed_s": round(elapsed, 3),
                    "tracemalloc_current_bytes": current,
                    "tracemalloc_peak_bytes": peak,
                }
            else:
                latencies = []
                sizes = []
                errors = []
                lock = threading.Lock()

                def client_loop(_index):
                    local_latencies = []
                    local_sizes = []
                    local_errors = []
                    for _ in range(args.requests_per_client):
                        try:
                            status, size, latency = _get(path)
                            if status != 200:
                                local_errors.append(f"HTTP {status}")
                            local_latencies.append(latency)
                            local_sizes.append(size)
                        except Exception as exc:
                            local_errors.append(f"{type(exc).__name__}: {exc}")
                    with lock:
                        latencies.extend(local_latencies)
                        sizes.extend(local_sizes)
                        errors.extend(local_errors)

                started = time.perf_counter()
                with ThreadPoolExecutor(max_workers=args.clients) as pool:
                    list(pool.map(client_loop, range(args.clients)))
                elapsed = time.perf_counter() - started
                result["burst"] = {
                    "requests": len(sizes),
                    "errors": errors[:10],
                    "error_count": len(errors),
                    "elapsed_s": round(elapsed, 3),
                    "max_payload_bytes": max(sizes) if sizes else 0,
                    "min_payload_bytes": min(sizes) if sizes else 0,
                    "latency_p50_ms": round(sorted(latencies)[len(latencies)//2], 3)
                    if latencies else None,
                    "latency_p95_ms": round(
                        sorted(latencies)[min(len(latencies)-1,
                                             int((len(latencies)-1)*0.95))], 3)
                    if latencies else None,
                }
                result["after_burst"] = _memory()
                gc.collect()
                result["after_gc"] = _memory()
                time.sleep(1.0)
                result["after_1s"] = _memory()
            result["after"] = _memory()
            if args.tracemalloc:
                current, peak = tracemalloc.get_traced_memory()
                snapshot = tracemalloc.take_snapshot()
                top = []
                for stat in snapshot.statistics("lineno")[:12]:
                    top.append({
                        "file": str(stat.traceback[0].filename)
                        if stat.traceback else None,
                        "line": stat.traceback[0].lineno
                        if stat.traceback else None,
                        "size_bytes": stat.size,
                        "count": stat.count,
                    })
                result["tracemalloc"] = {
                    "current_bytes": current,
                    "peak_bytes": peak,
                    "top_allocations": top,
                }
        finally:
            service["stop"]()
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
