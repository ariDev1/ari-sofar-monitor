#!/usr/bin/env python3
"""Isolated Phase 10 soak harness (synthetic fixtures only).

Runs a bounded synthetic Viewer workload (API polling plus optional headless
browser UI) and records CPU, RSS, latency, payload and browser-heap samples.
It never touches production config, databases, services or hardware.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))


def _rss_kb() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def _cpu_seconds() -> float:
    try:
        fields = Path("/proc/self/stat").read_text().split()
        return (int(fields[13]) + int(fields[14])) / os.sysconf("SC_CLK_TCK")
    except Exception:
        return 0.0


def _p95(values):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1,
                             max(0, int(round((len(ordered) - 1) * 0.95))))], 3)


def _get(url):
    started = time.perf_counter()
    with urllib.request.urlopen(url, timeout=10) as response:
        body = response.read()
    return response.status, len(body), (time.perf_counter() - started) * 1000.0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--output")
    parser.add_argument("--label", default="soak")
    args = parser.parse_args()
    stop = threading.Event()
    errors: list[str] = []
    latencies: list[float] = []
    payload_sizes: dict[str, int] = {}
    request_count = {"n": 0}
    heap_samples = []
    with tempfile.TemporaryDirectory(prefix="ari-phase10-soak-") as tmp:
        from test_interactive_control_browser import _start_control_service
        service = _start_control_service(Path(tmp))
        base = service["url"].rstrip("/")
        urls = {
            "control_summary": f"{base}/api/v1/ems/devices/inverter_home/control?view=summary",
            "control_full": f"{base}/api/v1/ems/devices/inverter_home/control",
            "latest": f"{base}/api/v1/ems/devices/inverter_home/latest",
            "ems_status": f"{base}/api/v1/ems-controller/status",
        }

        def api_loop():
            cycle = 0
            while not stop.is_set():
                keys = ["control_summary", "latest", "ems_status"]
                if cycle % 5 == 0:
                    keys.append("control_full")
                for key in keys:
                    try:
                        status, size, latency = _get(urls[key])
                        if status != 200:
                            errors.append(f"{key} HTTP {status}")
                        latencies.append(latency)
                        payload_sizes[key] = size
                        request_count["n"] += 1
                    except Exception as exc:
                        errors.append(f"{key}: {type(exc).__name__}: {exc}")
                cycle += 1
                stop.wait(max(0.1, args.interval))

        thread = threading.Thread(target=api_loop, daemon=True)
        thread.start()
        browser_context = None
        page = None
        if args.browser:
            try:
                from playwright.sync_api import sync_playwright
                browser_context = sync_playwright().start()
                browser = browser_context.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 1000})
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#control-open").click()
                page.locator("#inverter-control-panel").wait_for(
                    state="visible", timeout=10000)
            except Exception as exc:
                errors.append(f"browser: {type(exc).__name__}: {exc}")
        try:
            started = time.monotonic()
            rss_start = _rss_kb()
            cpu_start = _cpu_seconds()
            samples = []
            while time.monotonic() - started < args.seconds:
                elapsed = time.monotonic() - started
                sample = {
                    "t_s": round(elapsed, 2),
                    "rss_kb": _rss_kb(),
                    "requests": request_count["n"],
                }
                if page is not None:
                    try:
                        heap = page.evaluate("""() => performance.memory ? {
                            used: performance.memory.usedJSHeapSize,
                            total: performance.memory.totalJSHeapSize,
                        } : null""")
                        if heap:
                            sample["browser_heap_used_bytes"] = heap["used"]
                            heap_samples.append(heap["used"])
                    except Exception:
                        pass
                samples.append(sample)
                time.sleep(min(5.0, max(0.1, args.seconds / 10.0)))
            elapsed = max(0.001, time.monotonic() - started)
            cpu_delta = max(0.0, _cpu_seconds() - cpu_start)
            rss_end = _rss_kb()
            result = {
                "label": args.label,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "duration_s": round(elapsed, 2),
                "api_requests": request_count["n"],
                "api_errors": len(errors),
                "error_samples": errors[:10],
                "latency_ms_p50": round(statistics.median(latencies), 3) if latencies else None,
                "latency_ms_p95": _p95(latencies),
                "max_payload_bytes": payload_sizes,
                "rss_kb_start": rss_start,
                "rss_kb_end": rss_end,
                "rss_growth_kb": rss_end - rss_start,
                "cpu_seconds": round(cpu_delta, 3),
                "cpu_pct_of_one_core": round(cpu_delta / elapsed * 100.0, 2),
                "browser": {
                    "enabled": page is not None,
                    "heap_samples": len(heap_samples),
                    "heap_used_first": heap_samples[0] if heap_samples else None,
                    "heap_used_last": heap_samples[-1] if heap_samples else None,
                    "heap_growth_bytes": (
                        heap_samples[-1] - heap_samples[0] if heap_samples else None),
                },
                "samples": samples,
                "note": ("Synthetic isolated Viewer fixture; short bounded run "
                         "does not replace a full 24 h production-like soak. "
                         "Script supports --seconds 86400."),
            }
        finally:
            stop.set()
            thread.join(5)
            if page is not None:
                try:
                    page.close()
                    browser_context.stop()
                except Exception:
                    pass
            service["stop"]()
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
