#!/usr/bin/env python3
"""Isolated Phase 11 unified Control performance benchmark (synthetic fixtures only).

Measures Viewer API payload/latency and optional headless-browser metrics
against a temporary synthetic app. Never opens production config, databases,
services, serial ports, gateways or physical devices.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))


def rss_kb() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def cpu_ticks() -> int:
    try:
        fields = Path("/proc/self/stat").read_text().split()
        return int(fields[13]) + int(fields[14])
    except Exception:
        return 0


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
    return round(ordered[index], 4)


def http_get(url, headers=None, timeout=10.0):
    request = urllib.request.Request(url, headers=headers or {})
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
        status = response.status
        headers_out = dict(response.headers.items())
    elapsed = (time.perf_counter() - started) * 1000.0
    return status, body, headers_out, elapsed


def measure_api(service, *, requests=20):
    base = service["url"].rstrip("/")
    device = "inverter_home"
    urls = {
        "control_full": f"{base}/api/v1/ems/devices/{device}/control",
        "control_summary": f"{base}/api/v1/ems/devices/{device}/control?view=summary",
        "latest": f"{base}/api/v1/ems/devices/{device}/latest",
        "ems_status": f"{base}/api/v1/ems-controller/status",
        "ems_unified_control": f"{base}/api/v1/ems-controller/control",
        "ems_profiles": f"{base}/api/v1/ems-controller/profiles",
    }
    results = {}
    for name, url in urls.items():
        latencies = []
        size = 0
        status = None
        etag = None
        for _ in range(requests):
            try:
                status, body, headers, elapsed = http_get(url)
            except Exception as exc:
                results[name] = {"error": f"{type(exc).__name__}: {exc}"}
                break
            latencies.append(elapsed)
            size = len(body)
            etag = headers.get("ETag") or headers.get("etag")
        else:
            results[name] = {
                "status": status,
                "payload_bytes": size,
                "p50_ms": percentile(latencies, 0.50),
                "p95_ms": percentile(latencies, 0.95),
                "max_ms": round(max(latencies), 4),
                "etag": etag,
            }
    return results


def measure_browser(service, *, duration=6.0):
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    requests = []
    responses = []
    errors = []
    with sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        page.on("request", lambda req: requests.append({
            "url": req.url, "t": time.monotonic(),
            "method": req.method,
        }))
        page.on("response", lambda res: responses.append({
            "url": res.url,
            "bytes": int(res.headers.get("content-length") or 0),
        }))
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(service["url"])
        page.locator("#device-select option").nth(1).wait_for(
            state="attached", timeout=20000)
        page.locator("#control-open").click()
        page.locator("#inverter-control-panel").wait_for(
            state="visible", timeout=10000)
        page.locator("#unified-ownership").wait_for(
            state="visible", timeout=15000)
        page.wait_for_function(
            "() => !['Loading', 'Loading…'].includes("
            "document.getElementById('control-status-badge')?.textContent?.trim())",
            timeout=15000)
        page.wait_for_timeout(1500)
        requests.clear()
        responses.clear()
        started = time.monotonic()
        page.wait_for_timeout(int(duration * 1000))
        window_requests = list(requests)
        window_responses = list(responses)
        ui_toggle_ms = page.evaluate("""() => {
            const button = document.getElementById('control-open');
            const started = performance.now();
            button.click();
            const elapsed = performance.now() - started;
            button.click();
            return elapsed;
        }""")
        page.wait_for_timeout(100)
        page.evaluate("""() => document.getElementById('control-open').click()""")
        heap = page.evaluate("""() => performance.memory ? {
            used: performance.memory.usedJSHeapSize,
            total: performance.memory.totalJSHeapSize,
            limit: performance.memory.jsHeapSizeLimit
        } : null""")
        # Toggle the unified panel repeatedly and record bounded heap/request behavior.
        for _ in range(10):
            page.locator("#control-open").click()
            page.locator("#control-open").click()
        time.sleep(0.5)
        heap_after_toggle = page.evaluate("""() => performance.memory ? {
            used: performance.memory.usedJSHeapSize,
            total: performance.memory.totalJSHeapSize,
            limit: performance.memory.jsHeapSizeLimit
        } : null""")
        smooth = page.evaluate("""() => {
            const nav = performance.getEntriesByType('resource');
            return nav.length;
        }""")
        page.close()
        browser.close()
    counts = {}
    for item in window_requests:
        path = item["url"].split("://", 1)[-1]
        path = "/" + path.split("/", 1)[-1] if "/" in path else path
        key = path.split("?", 1)[0]
        counts[key] = counts.get(key, 0) + 1
    response_bytes = {}
    for item in window_responses:
        path = "/" + item["url"].split("://", 1)[-1].split("/", 1)[-1]
        key = path.split("?", 1)[0]
        response_bytes[key] = response_bytes.get(key, 0) + item["bytes"]
    return {
        "available": True,
        "duration_s": duration,
        "request_count": len(window_requests),
        "request_paths": counts,
        "requests_per_s": round(len(window_requests) / duration, 3),
        "transferred_bytes_visible": sum(item["bytes"] for item in window_responses),
        "response_bytes_by_path": response_bytes,
        "ui_panel_toggle_ms": round(ui_toggle_ms, 3),
        "heap": heap,
        "heap_after_panel_toggle": heap_after_toggle,
        "resource_entries": smooth,
        "page_errors": errors[:10],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    parser.add_argument("--label", default="baseline")
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--browser-duration", type=float, default=6.0)
    parser.add_argument("--idle-seconds", type=float, default=3.0)
    args = parser.parse_args()
    service = None
    with tempfile.TemporaryDirectory(prefix="ari-phase11-bench-") as tmp:
        from test_interactive_control_browser import _start_control_service
        from test_phase9c_operator_workflow_browser import _FakeEmsProxy
        service = _start_control_service(Path(tmp))
        service["runtime"].ems_controller_proxy = _FakeEmsProxy()
        try:
            # Warm up the synthetic app.
            http_get(service["url"] + "api/v1/version")
            time.sleep(0.5)
            rss_before = rss_kb()
            cpu_before = cpu_ticks()
            started = time.monotonic()
            time.sleep(max(0.0, args.idle_seconds))
            idle_wall = max(0.001, time.monotonic() - started)
            ticks_per_s = os.sysconf("SC_CLK_TCK")
            idle_cpu_pct = round(
                ((cpu_ticks() - cpu_before) / ticks_per_s) / idle_wall * 100, 2)
            api = measure_api(service, requests=args.requests)
            browser = (measure_browser(service, duration=args.browser_duration)
                       if args.browser else {"available": False, "reason": "not requested"})
            output = {
                "label": args.label,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "process": {
                    "rss_kb_before": rss_before,
                    "rss_kb_after": rss_kb(),
                    "idle_cpu_pct": idle_cpu_pct,
                    "idle_seconds": args.idle_seconds,
                },
                "api": api,
                "browser": browser,
                "note": ("Synthetic in-process Viewer fixture; CPU includes the "
                         "benchmark process and synthetic fixture threads; not a "
                         "production measurement."),
            }
        finally:
            if service is not None:
                service["stop"]()
    text = json.dumps(output, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
