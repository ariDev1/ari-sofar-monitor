#!/usr/bin/env python3
"""Isolated Phase 10 soak harness (synthetic fixtures only).

Runs a bounded synthetic Viewer workload (API polling plus optional headless
browser UI) and records CPU, RSS, latency, payload and browser-heap samples.
It never touches production config, databases, services or hardware.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))


def _status_field(pid: int, name: str) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith(name + ":"):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _rss_kb() -> int:
    return _status_field(os.getpid(), "VmRSS") or 0


def _process_tree_pids(root_pid: int) -> set[int]:
    """Return root plus all descendant PIDs from /proc PPid relationships."""
    parents: dict[int, int] = {}
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return {root_pid}
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text().split()
            pid = int(stat[0])
            ppid = int(stat[3])
            parents[pid] = ppid
        except (OSError, ValueError, IndexError):
            continue
    selected = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, ppid in parents.items():
            if ppid in selected and pid not in selected:
                selected.add(pid)
                changed = True
    return selected


def _process_tree_rss_kb(root_pid: int) -> int:
    total = 0
    for pid in _process_tree_pids(root_pid):
        total += _status_field(pid, "VmRSS") or 0
    return total


def _source_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for relative in ("pyproject.toml", "src/ari_sofar", "registers",
                     "requirements.lock"):
        candidate = root / relative
        if candidate.is_file():
            paths = [candidate]
        elif candidate.is_dir():
            paths = sorted(path for path in candidate.rglob("*")
                           if path.is_file() and "__pycache__" not in path.parts
                           and path.suffix not in (".pyc", ".pyo"))
        else:
            paths = []
        for path in paths:
            rel = path.relative_to(root).as_posix()
            digest.update(rel.encode("utf-8") + b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".tmp.{os.getpid()}")
    temp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    os.replace(temp, path)


def _git_revision(root: Path) -> dict:
    result = {}
    for key, args in (
            ("revision", ["rev-parse", "HEAD"]),
            ("branch", ["rev-parse", "--abbrev-ref", "HEAD"]),
            ("status", ["status", "--porcelain"])):
        try:
            proc = subprocess.run(
                ["git", "-C", str(root)] + args,
                capture_output=True, text=True, timeout=10, check=False)
            result[key] = proc.stdout.strip() if proc.returncode == 0 else None
        except Exception:
            result[key] = None
    return result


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
    parser.add_argument("--progress-file")
    parser.add_argument("--checkpoint-interval", type=float, default=60.0)
    parser.add_argument("--label", default="soak")
    args = parser.parse_args()
    stop = threading.Event()
    progress_path = Path(args.progress_file) if args.progress_file else None
    started_wall = time.time()
    started_utc = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                time.gmtime(started_wall))
    expected_completion_utc = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ",
        time.gmtime(started_wall + max(0.0, args.seconds)))
    revision_info = _git_revision(ROOT)
    source_fingerprint = _source_fingerprint(ROOT)
    harness_fingerprint = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    metadata = {
        "label": args.label,
        "pid": os.getpid(),
        "started_utc": started_utc,
        "expected_completion_utc": expected_completion_utc,
        "duration_s": args.seconds,
        "root": str(ROOT),
        "revision": revision_info.get("revision"),
        "branch": revision_info.get("branch"),
        "git_status": revision_info.get("status"),
        "source_fingerprint": source_fingerprint,
        "harness_sha256": harness_fingerprint,
        "isolation": {
            "fixture": "temporary synthetic app + temporary SQLite only",
            "temp_parent": "/tmp/opencode",
            "production_ports_opened": False,
            "physical_hardware_required": False,
        },
        "progress_file": str(progress_path) if progress_path else None,
        "output_file": args.output,
    }
    previous_sigterm = signal.getsignal(signal.SIGTERM)

    def handle_stop(signum, _frame):
        stop.set()

    try:
        signal.signal(signal.SIGTERM, handle_stop)
        signal.signal(signal.SIGINT, handle_stop)
    except ValueError:
        pass
    errors: list[str] = []
    latencies: list[float] = []
    payload_sizes: dict[str, int] = {}
    request_count = {"n": 0}
    heap_samples = []
    Path("/tmp/opencode").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ari-phase10-soak-",
                                     dir="/tmp/opencode") as tmp:
        metadata["isolation"]["temp_dir"] = tmp
        from test_interactive_control_browser import _start_control_service
        service = _start_control_service(Path(tmp))
        metadata["isolation"]["fixture_database"] = str(service["production"])
        metadata["isolation"]["viewer_url"] = service["url"]
        if progress_path:
            _atomic_json(progress_path, {
                "status": "starting", "metadata": metadata,
                "updated_utc": started_utc,
            })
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
            last_checkpoint = 0.0
            rss_start = _rss_kb()
            cpu_start = _cpu_seconds()
            samples = []
            while time.monotonic() - started < args.seconds:
                elapsed = time.monotonic() - started
                sample = {
                    "t_s": round(elapsed, 2),
                    "rss_kb": _rss_kb(),
                    "rss_anon_kb": _status_field(os.getpid(), "RssAnon"),
                    "tree_rss_kb": _process_tree_rss_kb(os.getpid()),
                    "threads": len(list(Path(f"/proc/{os.getpid()}/task").iterdir()))
                    if Path(f"/proc/{os.getpid()}/task").is_dir() else None,
                    "gc_counts": list(gc.get_count()),
                    "requests": request_count["n"],
                    "cpu_seconds": round(_cpu_seconds() - cpu_start, 3),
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
                if progress_path and (
                        elapsed == 0 or
                        time.monotonic() - last_checkpoint >=
                        max(1.0, args.checkpoint_interval) or
                        time.monotonic() - started >= args.seconds):
                    last_checkpoint = time.monotonic()
                    checkpoint = {
                        "status": (
                            "completed"
                            if time.monotonic() - started >= args.seconds
                            else "running"),
                        "metadata": metadata,
                        "updated_utc": time.strftime(
                            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "elapsed_s": round(elapsed, 2),
                        "remaining_s": round(
                            max(0.0, args.seconds - elapsed), 2),
                        "api_requests": request_count["n"],
                        "api_errors": len(errors),
                        "error_samples": errors[:10],
                        "latency_ms_p50": (
                            round(statistics.median(latencies), 3)
                            if latencies else None),
                        "latency_ms_p95": _p95(latencies),
                        "max_payload_bytes": dict(payload_sizes),
                        "rss_kb_current": sample["rss_kb"],
                        "rss_anon_kb_current": sample.get("rss_anon_kb"),
                        "tree_rss_kb_current": sample.get("tree_rss_kb"),
                        "threads_current": sample.get("threads"),
                        "gc_counts_current": sample.get("gc_counts"),
                        "browser_heap_used_bytes_last": (
                            heap_samples[-1] if heap_samples else None),
                        "samples_recorded": len(samples),
                        "recent_samples": samples[-30:],
                        "checkpoint_interval_s": args.checkpoint_interval,
                    }
                    _atomic_json(progress_path, checkpoint)
                time.sleep(min(5.0, max(0.1, args.seconds / 10.0)))
            elapsed = max(0.001, time.monotonic() - started)
            cpu_delta = max(0.0, _cpu_seconds() - cpu_start)
            rss_end = _rss_kb()
            result = {
                "label": args.label,
                "metadata": metadata,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "completed": time.monotonic() - started >= args.seconds - 0.1,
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
                "gc_counts_at_end": list(gc.get_count()),
                "rss_peak_kb": max((item["rss_kb"] for item in samples),
                                   default=rss_end),
                "tree_rss_peak_kb": max(
                    (item.get("tree_rss_kb") or 0 for item in samples),
                    default=0),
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
        temp_output = Path(args.output).with_name(
            Path(args.output).name + f".tmp.{os.getpid()}")
        temp_output.write_text(text + "\n")
        os.replace(temp_output, args.output)
    if progress_path:
        _atomic_json(progress_path, {
            "status": "completed" if result.get("completed") else "stopped",
            "metadata": metadata,
            "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "elapsed_s": result.get("duration_s"),
            "remaining_s": 0,
            "summary": {k: v for k, v in result.items()
                        if k not in ("samples",)},
            "recent_samples": result.get("samples", [])[-30:],
            "final_output": str(args.output) if args.output else None,
        })
    print(text)


if __name__ == "__main__":
    main()
