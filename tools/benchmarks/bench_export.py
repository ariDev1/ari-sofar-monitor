"""Isolated HTTP export responsiveness benchmark (no workers, no physical device).

Measures one bounded export while sequential API probes, concurrent WebSocket
cycle notifications and a simulated slow client exercise the event loop. The
database is an existing synthetic file supplied by the caller; production files
are never opened. JSON output is machine-readable.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import resource
import statistics
import sys
import time

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ari_sofar.catalogue import load_catalogue  # noqa: E402
from ari_sofar.devices import Settings, get_device, load_settings  # noqa: E402
from ari_sofar.web.application import create_app  # noqa: E402
from ari_sofar.web.keys import RUNTIME  # noqa: E402


async def _run(args) -> dict:
    database = Path(args.database).resolve()
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id=args.device, name=args.device,
                     address="SET_LOCALLY", enabled=False)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    app = create_app(Settings(str(database), "", (device,)),
                     {device.id: catalogue}, database, start_workers=False)
    runtime = app[RUNTIME]
    runtime.loop = asyncio.get_running_loop()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    ws_url = f"ws://127.0.0.1:{port}/ws/v1/measurements"
    api_latencies: list[float] = []
    ws_receipts: list[float] = []
    stop = asyncio.Event()

    async def api_probe():
        async with aiohttp.ClientSession() as session:
            while not stop.is_set():
                started = time.perf_counter()
                async with session.get(base_url + "/api/v1/version") as response:
                    await response.read()
                    assert response.status == 200
                api_latencies.append((time.perf_counter() - started) * 1000)

    async def publish_notifications():
        index = 0
        next_at = time.perf_counter()
        while not stop.is_set():
            runtime.publish(device.id, "synthetic-cycle",
                            **({"marker": str(index)} if index < 0 else {}))
            index += 1
            next_at += 0.1
            delay = next_at - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)

    async def ws_reader():
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(ws_url) as websocket:
                while not stop.is_set():
                    try:
                        message = await asyncio.wait_for(
                            websocket.receive(), timeout=0.2)
                    except asyncio.TimeoutError:
                        continue
                    if message.type == aiohttp.WSMsgType.TEXT:
                        ws_receipts.append(time.perf_counter())

    async def export_once(layer, format_):
        params = {
            "device": device.id, "start": args.start, "end": args.end,
            "layer": layer, "format": format_,
        }
        started = time.perf_counter()
        async with aiohttp.ClientSession() as session:
            async with session.get(base_url + "/api/v1/export", params=params) as response:
                status = response.status
                size = 0
                if args.slow and response.status == 200:
                    while True:
                        chunk = await response.content.read(64 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        await asyncio.sleep(args.slow / 1000.0)
                else:
                    body = await response.read()
                    size = len(body)
                headers = {
                    "content_type": response.headers.get("Content-Type"),
                    "disposition": response.headers.get("Content-Disposition"),
                }
        return {
            "status": status, "bytes": size,
            "seconds": round(time.perf_counter() - started, 4),
            **headers,
        }

    probes = [asyncio.create_task(api_probe()),
              asyncio.create_task(publish_notifications()),
              asyncio.create_task(ws_reader())]
    await asyncio.sleep(0.25)
    export_result = await export_once(args.layer, args.format)
    # Keep collecting briefly so latency/WS observations settle after export.
    await asyncio.sleep(0.15)
    stop.set()
    await asyncio.gather(*probes, return_exceptions=True)
    await runner.cleanup()
    api_latencies.sort()
    ws_gaps = [
        round((later - earlier) * 1000, 3)
        for earlier, later in zip(ws_receipts, ws_receipts[1:])
    ]
    return {
        "database": str(database),
        "device": device.id,
        "export": export_result,
        "api": {
            "samples": len(api_latencies),
            "median_ms": round(statistics.median(api_latencies), 3)
            if api_latencies else None,
            "p95_ms": round(api_latencies[min(len(api_latencies) - 1,
                                              int(len(api_latencies) * 0.95))], 3)
            if api_latencies else None,
            "max_ms": round(max(api_latencies), 3) if api_latencies else None,
        },
        "websocket": {
            "messages": len(ws_receipts),
            "max_gap_ms": round(max(ws_gaps), 3) if ws_gaps else None,
        },
        "peak_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--device", default="dev0")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--layer", default="decoded",
                        choices=("decoded", "raw", "calculated"))
    parser.add_argument("--format", default="csv", choices=("csv", "jsonl"))
    parser.add_argument("--slow", type=float, default=0.0,
                        help="Delay milliseconds per 64 KiB chunk")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = asyncio.run(_run(args))
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
