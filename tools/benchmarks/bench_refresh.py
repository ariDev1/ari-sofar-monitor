"""Measure 4-second live history refresh request counts and server query load.

Isolated synthetic SQLite database, no acquisition workers, no physical device.
Publishes simulated cycle notifications at 1 Hz while a headless Chromium page
observes live history; records HTTP request counts and server-side query counts,
latency and max concurrency for one and two simultaneous browser clients.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import threading
import time

from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from ari_sofar.devices import Settings  # noqa: E402
from ari_sofar.web.application import create_app  # noqa: E402
from ari_sofar.web.keys import RUNTIME  # noqa: E402
from test_history_layers_browser import build_history_database  # noqa: E402


def _instrument(runtime):
    lock = threading.Lock()
    stats = {
        name: {"calls": 0, "active": 0, "max_active": 0, "durations": []}
        for name in ("latest", "series", "diagnostic_history", "latest_internal")
    }

    def wrap(name):
        original = getattr(runtime.queries, name)

        def wrapped(*args, **kwargs):
            started = time.perf_counter()
            with lock:
                entry = stats[name]
                entry["active"] += 1
                entry["calls"] += 1
                entry["max_active"] = max(entry["max_active"], entry["active"])
            try:
                return original(*args, **kwargs)
            finally:
                elapsed = (time.perf_counter() - started) * 1000
                with lock:
                    stats[name]["active"] -= 1
                    stats[name]["durations"].append(elapsed)

        setattr(runtime.queries, name, wrapped)

    for method in stats:
        wrap(method)
    return stats


def _summary(entry):
    values = sorted(entry["durations"])
    return {
        "calls": entry["calls"],
        "max_active": entry["max_active"],
        "median_ms": round(statistics.median(values), 3) if values else None,
        "p95_ms": round(values[min(len(values) - 1, int(len(values) * 0.95))], 3)
        if values else None,
        "max_ms": round(max(values), 3) if values else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--seconds", type=float, default=13.0)
    parser.add_argument("--clients", type=int, default=1)
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    import tempfile
    with tempfile.TemporaryDirectory(prefix="v092-refresh-") as temp_dir:
        database = Path(temp_dir) / "refresh.sqlite"
        device, catalogue = build_history_database(database)
        app = create_app(
            Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                     (device,)),
            {device.id: catalogue}, database, start_workers=False)
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        result = {}
        stop_flag = {"stop": False, "events": 0}

        def server_thread():
            asyncio.set_event_loop(loop)

            async def start():
                runner = web.AppRunner(app)
                await runner.setup()
                site = web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                runtime = app[RUNTIME]
                runtime.loop = loop
                result["runtime"] = runtime
                result["stats"] = _instrument(runtime)
                result["runner"] = runner
                result["port"] = site._server.sockets[0].getsockname()[1]

                async def ticker():
                    while not stop_flag["stop"]:
                        runtime.publish(device.id, "simulated-cycle")
                        stop_flag["events"] += 1
                        await asyncio.sleep(1.0)

                result["ticker"] = asyncio.create_task(ticker())
                ready.set()
                while not stop_flag["stop"]:
                    await asyncio.sleep(0.05)
                result["ticker"].cancel()
                await asyncio.gather(result["ticker"], return_exceptions=True)

            loop.run_until_complete(start())
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

        thread = threading.Thread(target=server_thread, daemon=True)
        thread.start()
        assert ready.wait(10)
        base_url = f"http://127.0.0.1:{result['port']}/"
        request_events = []
        request_counts = {}
        console_errors = []
        pages = []
        with sync_playwright() as tool:
            browser = tool.chromium.launch()
            for index in range(args.clients):
                context = browser.new_context(viewport={"width": 1366, "height": 900})
                page = context.new_page()
                pages.append((context, page))
                page.on("console", lambda message: console_errors.append(message.text)
                        if message.type == "error" else None)

                def on_request(request, index=index):
                    url = request.url
                    if "/api/" not in url:
                        return
                    path = url.split("/api/", 1)[1].split("?", 1)[0]
                    key = f"client{index}:{path}"
                    request_counts[key] = request_counts.get(key, 0) + 1
                    request_events.append((time.monotonic(), index, path, url))

                page.on("request", on_request)
            for _, page in pages:
                page.goto(base_url)
                page.locator("#device-select option").first.wait_for(
                    state="attached", timeout=20000)
                page.locator("#history-plot circle").first.wait_for(timeout=15000)
            pages[0][1].wait_for_timeout(1000)
            window_start = time.monotonic()
            window_counts_before = dict(request_counts)
            pages[0][1].wait_for_timeout(int(args.seconds * 1000))
            elapsed = time.monotonic() - window_start
            window_counts = {
                key: value - window_counts_before.get(key, 0)
                for key, value in request_counts.items()
                if value - window_counts_before.get(key, 0) > 0
            }
            window_events = [
                event for event in request_events
                if event[0] >= window_start and "history/series" in event[2]
            ]
            history_times = {}
            history_query_modes = {"initial_full": 0, "incremental_after": 0,
                                   "older_before": 0}
            for at, index, path, url in window_events:
                query = url.split("?", 1)[1] if "?" in url else ""
                params = dict(pair.split("=", 1) for pair in query.split("&") if "=" in pair)
                if "after" in params:
                    history_query_modes["incremental_after"] += 1
                elif "before" in params:
                    history_query_modes["older_before"] += 1
                else:
                    history_query_modes["initial_full"] += 1
                channel = params.get("channel", "?")
                history_times.setdefault(f"client{index}:{channel}", []).append(at)
            pause_result = {}
            if pages:
                page = pages[0][1]
                series_count = lambda: sum(
                    value for key, value in request_counts.items()
                    if key.startswith("client0:") and "history/series" in key)
                page.locator("#history-pause").click()
                page.wait_for_timeout(300)
                at_pause = series_count()
                page.wait_for_timeout(5000)
                after_pause = series_count()
                page.locator("#history-live").click()
                page.wait_for_timeout(5000)
                after_resume = series_count()
                pause_result = {
                    "history_requests_at_pause": at_pause,
                    "history_requests_during_pause_5s": after_pause - at_pause,
                    "pause_stopped_history_requests": after_pause == at_pause,
                    "history_requests_after_resume_5s": after_resume - after_pause,
                    "resume_restored_history_requests": after_resume > after_pause,
                    "history_mode_after_resume": page.locator("#history-mode").inner_text(),
                }
            for context, page in pages:
                page.close()
                context.close()
            browser.close()
        stop_flag["stop"] = True
        thread.join(5)
        intervals = {}
        for channel, times in history_times.items():
            if len(times) > 1:
                intervals[channel] = {
                    "requests": len(times),
                    "min_interval_s": round(min(b - a for a, b in zip(times, times[1:])), 3),
                }
            else:
                intervals[channel] = {"requests": len(times), "min_interval_s": None}
        runtime = result["runtime"]
        output = {
            "clients": args.clients,
            "measurement_seconds": round(elapsed, 2),
            "simulated_cycle_notifications": stop_flag["events"],
            "physical_device_requests": 0,
            "window_http_request_counts": dict(sorted(window_counts.items())),
            "whole_session_http_request_counts": dict(sorted(request_counts.items())),
            "window_history_query_modes": history_query_modes,
            "window_history_series": intervals,
            "server_query_stats": {
                name: _summary(entry)
                for name, entry in result["stats"].items()
            },
            "pause_resume_measurement": pause_result,
            "console_errors": console_errors,
        }
        Path(args.output).write_text(json.dumps(output, indent=2) + "\n")
        print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
