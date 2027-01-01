#!/usr/bin/env python3
"""Synthetic benchmark for compact 60-minute History and 15-minute baseline.

No production database/config/service, serial port, gateway, inverter or real
network endpoint is touched.  All state is temporary and synthetic; Viewer and
owner HTTP use loopback only.  Sections:

    owner       3600 acquisition cycles: compact-60 vs 15-minute retention,
                cycle timing/CPU/RSS, compact vs materialized buffer memory,
                raw query latency and transfer volume.
    viewer      Viewer 4-series exact retrieval (60-minute 14,400 samples vs
                15-minute 3,604 samples), owner transfer volume/cache, rolling
                incremental update.
    render      Chromium/OffscreenCanvas rendering and resource accumulation for
                4-series 60-minute vs 15-minute plots, rolling updates and
                sample inspection.
    concurrent  Owner acquisition latency/CPU with and without a continuous
                Viewer raw-history/reconstruction query child process.

Run one or more sections, e.g.:
    PYTHONPATH=src:. .venv/bin/python \
        tools/benchmarks/bench_history_compact_60.py all
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import multiprocessing as mp
import os
from pathlib import Path
import re
import resource
import statistics
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "tests", ROOT / "tools" / "benchmarks"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


def _rss_kib() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _deep_size(value, _seen: set[int] | None = None) -> int:
    import sys as _sys
    from array import array
    seen = _seen if _seen is not None else set()
    obj_id = id(value)
    if obj_id in seen:
        return 0
    seen.add(obj_id)
    if isinstance(value, dict):
        return (_sys.getsizeof(value) + sum(
            _deep_size(key, seen) + _deep_size(item, seen)
            for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return _sys.getsizeof(value) + sum(
            _deep_size(item, seen) for item in value)
    slots = getattr(type(value), "__slots__", None)
    if slots:
        return _sys.getsizeof(value) + sum(
            _deep_size(getattr(value, slot, None), seen)
            for slot in slots if hasattr(value, slot))
    if isinstance(value, array):
        return _sys.getsizeof(value) + len(value) * value.itemsize
    return _sys.getsizeof(value)


def _configured_transport():
    from test_shared_acquisition import FakeReadTransport
    transport = FakeReadTransport()
    for index in range(4):
        transport.words[0x0480 + index] = 0xFFFF
    transport.words[0x048D] = 2300
    transport.words[0x048E] = 100
    transport.words[0x048F] = 100
    transport.words[0x0492] = 200
    transport.words[0x0493] = (-30) & 0xFFFF
    transport.words[0x0586] = 100
    transport.words[0x0589] = 40
    return transport


def _new_owner(tmp_path: Path, *, retention: str = "compact-60"):
    import bench_ram_first as bf
    from ari_sofar.local_acquisition.config import load_local_acquisition_config
    from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
    config = load_local_acquisition_config(
        bf._write_owner_config(tmp_path, "summaries"))
    clock = bf.FakeClock()
    transport = _configured_transport()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall)
    if retention == "15min":
        # Emulate the previous 15-minute implementation: bounded by 1,024
        # cycles rather than the new 60-minute time window.
        owner.runtime.ring.raw_history_seconds = 10 ** 9
        owner.runtime.ring.max_raw_cycles = 1024
    return owner, clock, transport


def _raw_ac_words(active_w=100):
    words = [0] * 62
    words[0:4] = [0xFFFF] * 4
    words[4] = 5000
    words[5] = active_w
    words[8] = (-20) & 0xFFFF
    words[13] = 2300
    words[14] = 100
    words[15] = active_w
    words[18] = 200
    words[19] = (-30) & 0xFFFF
    return words


def _synthetic_cycle(index: int, at: datetime, *, catalogue_id: str,
                     catalogue_version: str):
    stamp = at.isoformat()
    provenance = {
        "source": "local_acquisition", "device_id": "inverter_home",
        "owner_id": "synthetic-owner", "acquisition_sequence": index + 1,
        "catalogue_id": catalogue_id, "catalogue_version": catalogue_version,
        "write_capability": False,
    }

    def block(name, words):
        return {
            "block_name": name, "raw_words": words, "outcome": "success",
            "fresh": True, "error_category": None, "error": None,
            "request_started_at": stamp, "response_received_at": stamp,
            "recorded_at": stamp, "observed_sequence": index + 1,
            "catalogue_id": catalogue_id,
            "catalogue_version": catalogue_version,
            "provenance": dict(provenance),
        }

    blocks = {
        "ac": block("ac", _raw_ac_words(100 + index % 10)),
        "pv": block("pv", [2300, 100, 100, 2295, 100, 40]),
        "battery": [100],
    }
    if index % 5 == 0:
        blocks["state"] = block("state", [2])
    return blocks


def _fetch_all_raw(owner, start_iso, end_iso, blocks, *,
                   limit: int = 5000) -> dict:
    observations = []
    after = None
    pages = 0
    total_bytes = 0
    started = time.perf_counter()
    while True:
        page = owner.raw_history(
            start=start_iso, end=end_iso, blocks=blocks, limit=limit,
            after=after)
        pages += 1
        total_bytes += len(json.dumps(page, separators=(",", ":")).encode())
        observations.extend(page.get("observations") or [])
        if not page.get("has_more"):
            break
        after = page.get("next_after")
        if pages >= 10:
            break
    return {
        "pages": pages,
        "observations": len(observations),
        "json_bytes": total_bytes,
        "ms": round((time.perf_counter() - started) * 1000, 2),
        "has_more": bool(page.get("has_more")) if pages else False,
        "rows": observations,
    }


def _materialize_legacy_store(ring) -> dict:
    from ari_sofar.local_acquisition.compact_raw import (
        CompactRawObservation, unpack_raw_words,
    )
    old: dict[int, dict[str, object]] = {}
    for sequence, cycle in ring._raw_blocks.items():
        records: dict[str, object] = {}
        for name, record in cycle.records.items():
            if isinstance(record, CompactRawObservation):
                item = record.as_dict()
                if isinstance(item.get("provenance"), dict):
                    item["provenance"] = dict(item["provenance"])
                records[name] = item
            else:
                records[name] = unpack_raw_words(record)
        old[sequence] = records
    return old


def _measure_owner_retention(retention: str, cycles: int) -> dict:
    with tempfile.TemporaryDirectory(
            dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
            prefix=f"ari-bench-{retention}-") as tmp:
        tmp_path = Path(tmp)
        owner, clock, transport = _new_owner(tmp_path, retention=retention)
        try:
            owner.run_cycle()
            time.sleep(0.2)
            rss_before = _rss_kib()
            cpu_before = time.process_time()
            wall_start = time.perf_counter()
            walls = []
            for index in range(cycles - 1):
                clock.advance(1.0)
                transport.words[0x048D] = 2300 + (index % 20) * 5
                start = time.perf_counter()
                owner.run_cycle()
                walls.append((time.perf_counter() - start) * 1000.0)
            if owner.runtime is not None:
                owner.runtime.flush(timeout=10.0)
            cpu_ms = (time.process_time() - cpu_before) * 1000.0
            wall_total = time.perf_counter() - wall_start
            rss_after = _rss_kib()
            end = clock.wall()
            start15 = end - timedelta(minutes=15)
            start60 = end - timedelta(minutes=60)
            raw15 = _fetch_all_raw(
                owner, start15.isoformat(), end.isoformat(), ["ac", "pv"])
            raw60 = _fetch_all_raw(
                owner, start60.isoformat(), end.isoformat(), ["ac", "pv"])
            # Query latency median over repeated bounded raw-history calls.
            def query_latency(start_dt, blocks, repeat=5):
                values = []
                for _ in range(repeat):
                    begin = time.perf_counter()
                    owner.raw_history(
                        start=start_dt.isoformat(), end=end.isoformat(),
                        blocks=blocks, limit=5000)
                    values.append((time.perf_counter() - begin) * 1000.0)
                return round(statistics.median(values), 2)
            compact_memory = _deep_size(owner.runtime.ring._raw_blocks)
            materialized_legacy = _deep_size(
                _materialize_legacy_store(owner.runtime.ring))
            status = owner.runtime.status()
            return {
                "cycles": cycles,
                "cycle_ms": {
                    "avg": round(statistics.mean(walls), 3),
                    "p50": round(statistics.median(walls), 3),
                    "p95": round(sorted(walls)[
                        max(0, int(len(walls) * 0.95) - 1)], 3),
                    "max": round(max(walls), 3),
                },
                "cpu_ms": round(cpu_ms, 1),
                "cpu_pct_one_core": round(
                    cpu_ms / (wall_total * 1000.0) * 100.0, 2),
                "rss_before_kib": rss_before,
                "rss_after_kib": rss_after,
                "rss_delta_kib": rss_after - rss_before,
                "raw_retention_seconds": (
                    900.0 if retention == "15min" else 3600.0),
                "decoded_retention_seconds": 900.0,
                "buffer_memory_bytes": {
                    "compact_retained_store": compact_memory,
                    "materialized_legacy_retained_store": materialized_legacy,
                    "reduction_factor": round(
                        materialized_legacy / max(1, compact_memory), 2),
                },
                "raw_15min_full_query": {
                    "pages": raw15["pages"],
                    "observations": raw15["observations"],
                    "json_bytes": raw15["json_bytes"],
                    "ms": raw15["ms"],
                    "median_repeat_ms": query_latency(
                        start15, ["ac", "pv"]),
                },
                "raw_60min_full_query": {
                    "pages": raw60["pages"],
                    "observations": raw60["observations"],
                    "json_bytes": raw60["json_bytes"],
                    "ms": raw60["ms"],
                    "has_more": raw60["has_more"],
                    "window_truncated": bool(
                        owner.raw_history(
                            start=start60.isoformat(), end=end.isoformat(),
                            blocks=["ac"], limit=1
                        ).get("window", {}).get("retention_truncated")),
                    "median_repeat_ms": query_latency(
                        start60, ["ac", "pv"]),
                },
                "summary_rows": (
                    status.get("summaries") or {}).get(
                        "measurement_rows", 0),
                "ring_sample_rows": status["ram_history"][
                    "measurement_rows"],
                "ring_raw_block_rows": status["ram_history"]["block_rows"],
                "ring_raw_sequences": len(owner.runtime.ring._raw_blocks),
            }
        finally:
            owner.close()


def _owner_retention_worker(retention: str, cycles: int, queue) -> None:
    try:
        queue.put(_measure_owner_retention(retention, cycles))
    except Exception as exc:  # pragma: no cover - diagnostic
        queue.put({"error": f"{type(exc).__name__}: {exc}"})


def run_owner_section(cycles: int = 3600) -> dict:
    results = {}
    context = mp.get_context("spawn")
    for retention in ("15min", "compact-60"):
        queue = context.Queue()
        process = context.Process(
            target=_owner_retention_worker,
            args=(retention, cycles, queue))
        process.start()
        result = queue.get(timeout=max(120, cycles))
        process.join(timeout=30)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        results[retention] = result
    return results


def _viewer_app(owner, tmp_path: Path, catalogue):
    from ari_sofar.devices import CommunicationInterface, Device, Settings
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    from ari_sofar.storage import Store
    from ari_sofar.web.application import create_app
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue=catalogue.id,
        firmware="V120005", protocol_version="01.36",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)
    app = create_app(settings, {"inverter_home": catalogue}, str(database),
                     start_workers=False)
    return api, app


def run_viewer_section(cycles: int = 3600) -> dict:
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.catalogue import load_catalogue
    from ari_sofar.web import history_reconstruction, routes
    with tempfile.TemporaryDirectory(
            dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
            prefix="ari-bench-viewer-") as tmp:
        tmp_path = Path(tmp)
        owner, clock, _transport = _new_owner(tmp_path, retention="compact-60")
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        api, app = _viewer_app(owner, tmp_path, catalogue)
        base = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
        try:
            for index in range(cycles):
                at = base + timedelta(seconds=index)
                owner.runtime.ring.add_snapshot(
                    {"sequence": index + 1, "device_id": "inverter_home"},
                    [], at, _synthetic_cycle(
                        index, at, catalogue_id=catalogue.id,
                        catalogue_version=catalogue.version))
            end = base + timedelta(seconds=cycles - 1)
            owner_fetch = []
            original = routes._fetch_local_raw_history

            async def counted_fetch(device, **kwargs):
                page = await original(device, **kwargs)
                owner_fetch.append({
                    "blocks": list(kwargs.get("blocks") or []),
                    "after": kwargs.get("after"),
                    "rows": len(page.get("observations") or []),
                    "json_bytes": len(json.dumps(
                        page, separators=(",", ":")).encode()),
                })
                return page

            routes._fetch_local_raw_history = counted_fetch
            channels_60 = [
                "inverter_active_power_l1", "inverter_active_power_l2",
                "inverter_active_power_l3", "inverter_active_power_total",
            ]

            async def check():
                async with TestClient(TestServer(app)) as client:
                    url = "/api/v1/devices/inverter_home/history/series"
                    started = time.perf_counter()
                    responses = await asyncio.gather(*[
                        client.get(url, params={
                            "channel": channel, "start": base.isoformat(),
                            "end": end.isoformat(), "limit": 5000})
                        for channel in channels_60
                    ])
                    total_ms = (time.perf_counter() - started) * 1000.0
                    per_series = {}
                    total_samples = 0
                    total_bytes = 0
                    for channel, response in zip(channels_60, responses):
                        body = await response.read()
                        payload = json.loads(body)
                        total_samples += len(payload["samples"])
                        total_bytes += len(body)
                        per_series[channel] = {
                            "status": response.status,
                            "samples": len(payload["samples"]),
                            "response_bytes": len(body),
                            "resolution": payload.get("resolution"),
                        }
                    cache_stats = history_reconstruction.raw_observation_cache().stats()
                    owner_initial = list(owner_fetch)
                    # Rolling incremental request for all four series.
                    extra_at = base + timedelta(seconds=cycles)
                    owner.runtime.ring.add_snapshot(
                        {"sequence": cycles + 1,
                         "device_id": "inverter_home"},
                        [], extra_at, _synthetic_cycle(
                            cycles, extra_at, catalogue_id=catalogue.id,
                            catalogue_version=catalogue.version))
                    owner_fetch.clear()
                    cursor = payload["samples"][-1]["measurement_id"]
                    rolling_start = time.perf_counter()
                    rolling = await asyncio.gather(*[
                        client.get(url, params={
                            "channel": channel, "start": base.isoformat(),
                            "end": extra_at.isoformat(), "limit": 5000,
                            "after": cursor})
                        for channel in channels_60
                    ])
                    rolling_ms = (time.perf_counter() - rolling_start) * 1000.0
                    rolling_details = []
                    for channel, response in zip(channels_60, rolling):
                        body = await response.read()
                        payload_r = json.loads(body)
                        rolling_details.append({
                            "channel": channel,
                            "samples": len(payload_r["samples"]),
                            "response_bytes": len(body),
                        })
                    # 15-minute window comparison: 4 series x ~901 samples.
                    start15 = end - timedelta(seconds=900)
                    t15_start = time.perf_counter()
                    responses15 = await asyncio.gather(*[
                        client.get(url, params={
                            "channel": channel, "start": start15.isoformat(),
                            "end": end.isoformat(), "limit": 5000})
                        for channel in channels_60
                    ])
                    t15_ms = (time.perf_counter() - t15_start) * 1000.0
                    t15_body = [await response.read() for response in responses15]
                    t15_payloads = [json.loads(body) for body in t15_body]
                    return {
                        "60min_4_series": {
                            "total_ms": round(total_ms, 2),
                            "total_samples": total_samples,
                            "total_response_bytes": total_bytes,
                            "per_series": per_series,
                        },
                        "cache": cache_stats,
                        "owner_initial_fetch": owner_initial,
                        "rolling_update": {
                            "total_ms": round(rolling_ms, 2),
                            "series": rolling_details,
                            "owner_fetch": list(owner_fetch),
                        },
                        "15min_4_series": {
                            "total_ms": round(t15_ms, 2),
                            "total_samples": sum(
                                len(item["samples"]) for item in t15_payloads),
                            "total_response_bytes": sum(
                                len(body) for body in t15_body),
                        },
                    }

            result = asyncio.run(check())
            result["owner_initial_fetch_total_rows"] = sum(
                item["rows"] for item in result["owner_initial_fetch"])
            result["owner_initial_fetch_total_bytes"] = sum(
                item["json_bytes"] for item in result["owner_initial_fetch"])
            return result
        finally:
            routes._fetch_local_raw_history = original
            api.stop()
            owner.close()


FRONTEND = ROOT / "src/ari_sofar/web/frontend"


def _serve_frontend(route):
    url = route.request.url.split("?")[0]
    if url in ("http://localhost/", "http://localhost"):
        html = re.sub(r"<script.*?</script>", "",
                      (FRONTEND / "index.html").read_text())
        route.fulfill(content_type="text/html", body=html)
        return
    marker = "/static/"
    if marker in url:
        name = url.split(marker, 1)[1]
        candidate = (FRONTEND / name).resolve()
        if FRONTEND.resolve() in candidate.parents and candidate.is_file():
            route.fulfill(path=str(candidate))
            return
    route.abort()


RENDER_FIXTURE = """async ({count, source, resolution}) => {
  const history = await import('/static/js/history.js');
  window.chart = history;
  if (!window.__setup) { history.setupHistory(); window.__setup = true; }
  const {state} = history;
  const epoch = Date.UTC(2027, 0, 1);
  window.epoch = epoch;
  document.getElementById('history-window').value = '3600';
  state.deviceId = 'bench'; state.group = 'ac';
  state.location = 'inverter'; state.field = 'P';
  state.visible = new Set(['l1', 'l2', 'l3', 'total']);
  state.layerSamples = true; state.layerTrace = true; state.layerTrend = false;
  state.trendWindow = 15; state.trendMethod = 'mean'; state.pollInterval = 1;
  state.end = new Date(epoch + 3600 * 1000).toISOString();
  state.paused = false; state.follow = false; state.pinned = false;
  state.failures = new Map(); state.historyErrors = new Map();
  state.historyUnavailable = new Map();
  state.historyResolutions = new Map();
  state.historySessions = new Map();
  state.historySources = new Map();
  state.reconstructionNotes = new Map();
  state.selected = null; state.selectedEvidence = null;
  state.series = []; state.pages = new Map(); state.samples = [];
  const phases = ['l1', 'l2', 'l3', 'total'];
  for (let i = 0; i < phases.length; i++) {
    const phase = phases[i];
    const channel = 'inverter_active_power_' + phase;
    const points = Array.from({length: count}, (_, j) => {
      const at = new Date(epoch + 1000 * j).toISOString();
      const missing = source === 'omarchy_raw_reconstruction' && j === 1800;
      return {
        device_id: 'bench', measurement_id: i * 100000 + j + 1,
        cycle_id: j, block_id: j, raw_block_id: j, name: channel,
        series_id: channel, phase, unit: 'W',
        value: missing ? null :
          (j === 1600 && i === 0 ? 2000 :
            100 * Math.sin((j / 600) * 2 * Math.PI) + (i + 1) * 250),
        quality: missing ? 'communication_error' : 'fresh_success',
        outcome: missing ? 'communication_error' : 'success',
        fresh: !missing,
        error_category: missing ? 'transport_timeout' : null,
        error: missing ? 'synthetic timeout' : null,
        capability_status: 'supported',
        response_received_at: at, recorded_at: at, observed_at: at,
        source, resolution,
        aggregation: resolution === 'minute' ? 'mean' : 'raw_sample',
        catalogue_id: 'synthetic', catalogue_version: '1',
        decoder_version: 'fixture/1', block_name: 'ac',
        raw_address: 0x48F, raw_words: [100 + j],
        semantic_status: 'provisional',
        sign_status: 'unvalidated_preserved',
      };
    });
    state.pages.set(channel, points);
    state.series.push({phase, channel, unit: 'W'});
    state.historyResolutions.set(channel, resolution);
    state.historySessions.set(channel, 'bench-session');
    state.historySources.set(channel, source);
  }
  state.samples = state.series.flatMap(s => state.pages.get(s.channel)
    .map(point => ({...point, phase: s.phase, series_id: s.channel})))
    .sort((a, b) => a.response_received_at.localeCompare(
      b.response_received_at) || a.measurement_id - b.measurement_id);
  window.domStats = () => ({
    all: document.querySelectorAll('*').length,
    plot: document.querySelectorAll('#history-plot *').length,
    canvas: document.querySelectorAll('#history-plot canvas').length,
    missing: document.querySelectorAll(
      '#history-plot .history-missing-measurement').length,
    points: document.querySelectorAll(
      '#history-plot .history-sample-point').length,
  });
  window.waitFrame = async (old, timeout = 5000) => {
    const t = performance.now();
    while (true) {
      const canvas = document.querySelector('#history-plot canvas');
      if (canvas && canvas !== old && canvas.width > 300) return;
      if (performance.now() - t > timeout) throw new Error('worker timeout');
      await new Promise(resolve => setTimeout(resolve, 0));
    }
  };
  window.rollingUpdate = (id) => {
    const end = Date.parse(state.end) + 1000;
    state.end = new Date(end).toISOString();
    state.series.forEach((s, i) => {
      const points = state.pages.get(s.channel);
      points.shift();
      const at = new Date(end - 1000).toISOString();
      points.push({
        ...points.at(-1), measurement_id: i * 100000 + id,
        cycle_id: id, block_id: id, raw_block_id: id,
        response_received_at: at, recorded_at: at, observed_at: at,
        value: 100 * Math.sin((id / 600) * 2 * Math.PI) + (i + 1) * 250,
        quality: 'fresh_success', outcome: 'success', fresh: true,
        error_category: null, error: null,
      });
    });
    state.samples = state.series.flatMap(s => state.pages.get(s.channel)
      .map(point => ({...point, phase: s.phase, series_id: s.channel})))
      .sort((a, b) => a.response_received_at.localeCompare(
        b.response_received_at) || a.measurement_id - b.measurement_id);
  };
  window.__longtasks = [];
  try {
    new PerformanceObserver(list => {
      for (const entry of list.getEntries())
        window.__longtasks.push({start: entry.startTime,
                                 duration: entry.duration});
    }).observe({entryTypes: ['longtask']});
  } catch (e) {}
}
"""


def run_render_section() -> dict:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - optional dependency
        return {"skipped": f"playwright unavailable: {exc}"}
    out = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-precise-memory-info"])
        for label, count, source, resolution in (
                ("15min_4_series", 901, "local_acquisition", "raw_ram"),
                ("60min_4_series", 3600,
                 "omarchy_raw_reconstruction",
                 "exact_raw_reconstructed")):
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            legacy_requests = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: legacy_requests.append(
                request.url) if "/samples/" in request.url or
                "/cycles/" in request.url else None)
            page.route("**/*", _serve_frontend)
            page.goto("http://localhost/")
            page.evaluate(RENDER_FIXTURE, {
                "count": count, "source": source, "resolution": resolution})
            page.wait_for_timeout(150)
            cdp = page.context.new_cdp_session(page)
            cdp.send("Performance.enable")
            cdp.send("Runtime.enable")

            def process_stats():
                cdp.send("HeapProfiler.enable")
                cdp.send("HeapProfiler.collectGarbage")
                perf = {item["name"]: item["value"]
                        for item in cdp.send(
                            "Performance.getMetrics")["metrics"]}
                heap = cdp.send("Runtime.getHeapUsage")
                dom = cdp.send("Memory.getDOMCounters")
                return {
                    "js_heap_used_bytes": heap["usedSize"],
                    "js_heap_total_bytes": heap["totalSize"],
                    "perf_nodes": perf.get("Nodes"),
                    "dom_nodes": dom.get("nodes"),
                    "js_event_listeners": dom.get("jsEventListeners"),
                }

            before = process_stats()
            initial = page.evaluate("""async () => {
              window.__longtasks.length = 0;
              const old = document.querySelector('#history-plot canvas');
              const t = performance.now();
              chart.renderPlot();
              const sync = performance.now() - t;
              await waitFrame(old);
              const ready = performance.now() - t;
              await new Promise(r => setTimeout(r, 0));
              return {sync, ready, stats: domStats(),
                longtasks: window.__longtasks.map(e => e.duration)};
            }""")
            after_initial = process_stats()
            updates = page.evaluate("""async () => {
              window.__longtasks.length = 0;
              const frames = [];
              for (let k = 0; k < 20; k++) {
                rollingUpdate(10000 + k);
                const old = document.querySelector('#history-plot canvas');
                const t = performance.now();
                chart.renderPlot();
                const sync = performance.now() - t;
                await waitFrame(old);
                frames.push({sync, ready: performance.now() - t});
                await new Promise(r => setTimeout(r, 0));
              }
              return {frames, stats: domStats(),
                longtasks: window.__longtasks.map(e => e.duration)};
            }""")
            after_updates = process_stats()
            inspection = page.evaluate("""async () => {
              const sample = chart.state.pages.get(
                'inverter_active_power_l1')[100];
              const started = performance.now();
              await chart.select({...sample, phase: 'l1'}, true);
              const select_ms = performance.now() - started;
              return {
                select_ms,
                summary: document.getElementById('sample-summary').innerText,
                details: document.getElementById('sample-details').textContent,
                selected_source: chart.state.selected?.source || null,
              };
            }""")
            after_inspection = process_stats()
            out[label] = {
                "samples": count * 4,
                "initial": {
                    "sync_ms": round(initial["sync"], 2),
                    "frame_ready_ms": round(initial["ready"], 2),
                    "stats": initial["stats"],
                    "longtask_max_ms": round(max(
                        initial["longtasks"], default=0), 2),
                },
                "rolling_20": {
                    "sync_ms_median": round(statistics.median(
                        f["sync"] for f in updates["frames"]), 2),
                    "sync_ms_max": round(max(
                        f["sync"] for f in updates["frames"]), 2),
                    "frame_ready_ms_median": round(statistics.median(
                        f["ready"] for f in updates["frames"]), 2),
                    "frame_ready_ms_max": round(max(
                        f["ready"] for f in updates["frames"]), 2),
                    "stats": updates["stats"],
                    "longtask_count": len(updates["longtasks"]),
                    "longtask_max_ms": round(max(
                        updates["longtasks"], default=0), 2),
                },
                "resources": {
                    "before": before,
                    "after_initial": after_initial,
                    "after_20_updates": after_updates,
                    "after_inspection": after_inspection,
                    "heap_growth_after_updates_bytes": (
                        after_updates["js_heap_used_bytes"] -
                        after_initial["js_heap_used_bytes"]),
                    "dom_node_growth_after_updates": (
                        after_updates["dom_nodes"] -
                        after_initial["dom_nodes"]),
                },
                "inspection": {
                    "select_ms": round(inspection["select_ms"], 3),
                    "source": inspection["selected_source"],
                    "summary_has_provenance": (
                        "Exact raw reconstruction" in inspection["summary"]
                        if source == "omarchy_raw_reconstruction"
                        else "Recorded timestamp (UTC)" in inspection["summary"]),
                    "details_has_source": (
                        "shared local-acquisition RAM ring" in inspection["details"]
                        if source == "local_acquisition"
                        else "Omarchy retained raw AC/PV block"
                        in inspection["details"]),
                    "legacy_requests": len(legacy_requests),
                },
                "errors": errors,
                "workers": len(page.workers),
            }
            page.close()
        browser.close()
    return out


def _concurrent_query_child(port: int, token: str, start_iso: str,
                            end_iso: str, blocks, ready, stop, queue):
    from ari_sofar.local_acquisition.client import SnapshotClient
    from ari_sofar.reconstruction import reconstruct_series
    client = SnapshotClient("127.0.0.1", port=port, token=token)
    latencies = []
    recon_latencies = []
    total_bytes = 0
    count = 0
    rows = 0
    initial = {}
    error = None
    cursor = None
    try:
        ready.set()
        # Initial Viewer window retrieval (full retained raw page once), then
        # bounded incremental tails as the owner acquires new cycles.
        began = time.perf_counter()
        page = client.fetch_raw_history(
            start=start_iso, end=end_iso, blocks=blocks, limit=5000)
        initial_latency = (time.perf_counter() - began) * 1000.0
        encoded = len(json.dumps(page, separators=(",", ":")).encode())
        total_bytes += encoded
        observations = page.get("observations") or []
        rows += len(observations)
        if observations:
            cursor = max(int(item.get("raw_block_id") or 0)
                         for item in observations)
        ac = [item for item in observations
              if item.get("block_name") == "ac"]
        began = time.perf_counter()
        reconstruct_series(
            "inverter_active_power_l1", ac, device_id="inverter_home",
            catalogue_id=page.get("catalogue_id"),
            catalogue_version=page.get("catalogue_version"))
        initial_reconstruct = (time.perf_counter() - began) * 1000.0
        initial = {
            "latency_ms": round(initial_latency, 2),
            "bytes": encoded,
            "rows": len(observations),
            "reconstruct_ms": round(initial_reconstruct, 2),
        }
        while not stop.is_set() and count < 400:
            began = time.perf_counter()
            page = client.fetch_raw_history(
                start=start_iso, end=end_iso, blocks=blocks, limit=5000,
                after=cursor)
            latencies.append((time.perf_counter() - began) * 1000.0)
            encoded = len(json.dumps(page, separators=(",", ":")).encode())
            total_bytes += encoded
            observations = page.get("observations") or []
            rows += len(observations)
            if observations:
                cursor = max(cursor or 0, max(
                    int(item.get("raw_block_id") or 0)
                    for item in observations))
            ac = [item for item in observations
                  if item.get("block_name") == "ac"]
            began = time.perf_counter()
            if ac:
                reconstruct_series(
                    "inverter_active_power_l1", ac,
                    device_id="inverter_home",
                    catalogue_id=page.get("catalogue_id"),
                    catalogue_version=page.get("catalogue_version"))
            recon_latencies.append((time.perf_counter() - began) * 1000.0)
            count += 1
            time.sleep(0.002)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        client.close()
        def p50(values):
            return round(statistics.median(values), 2) if values else None
        def p95(values):
            if not values:
                return None
            ordered = sorted(values)
            return round(ordered[max(0, int(len(ordered) * 0.95) - 1)], 2)
        queue.put({
            "queries": count,
            "initial": initial,
            "query_p50_ms": p50(latencies),
            "query_p95_ms": p95(latencies),
            "reconstruct_p50_ms": p50(recon_latencies),
            "reconstruct_p95_ms": p95(recon_latencies),
            "bytes_total": total_bytes,
            "average_query_bytes": (round(total_bytes / (count + 1), 1)
                                    if count or initial else None),
            "rows_total": rows,
            "error": error,
        })


def run_concurrent_section(cycles: int = 300) -> dict:
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    results = {}
    for mode, retention, load_mode in (
            ("no_load_compact60", "compact-60", None),
            ("viewer_load_15min", "15min", "15min"),
            ("viewer_load_compact60", "compact-60", "60min")):
        with tempfile.TemporaryDirectory(
                dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
                prefix=f"ari-bench-conc-{mode}-") as tmp:
            tmp_path = Path(tmp)
            owner, clock, transport = _new_owner(tmp_path, retention=retention)
            api = None
            child = None
            try:
                # Preload the retained raw window (synthetic ring snapshots)
                # then run real acquisition cycles under optional query load.
                catalog_ids = ("sofar_hyd_g3_v06", "0.6.0")
                preload = 900 if retention == "15min" else 3600
                end_anchor = clock.wall()
                for index in range(preload):
                    at = end_anchor - timedelta(seconds=preload - index)
                    owner.runtime.ring.add_snapshot(
                        {"sequence": index + 1,
                         "device_id": "inverter_home"},
                        [], at, _synthetic_cycle(
                            index, at, catalogue_id=catalog_ids[0],
                            catalogue_version=catalog_ids[1]))
                if load_mode is not None:
                    api = LocalAcquisitionApi(
                        replace(owner.config.api, port=0), owner).start()
                    token = (tmp_path / "api.token").read_text()
                    query_end = clock.wall() + timedelta(seconds=cycles)
                    query_start = (query_end - timedelta(
                        seconds=900 if load_mode == "15min" else 3600))
                    ready = mp.Event()
                    stop = mp.Event()
                    queue = mp.Queue()
                    blocks = ["ac", "pv"] if load_mode == "15min" else ["ac"]
                    child = mp.Process(
                        target=_concurrent_query_child,
                        args=(api.port, token, query_start.isoformat(),
                              query_end.isoformat(), blocks, ready, stop,
                              queue))
                    child.start()
                    ready.wait(timeout=5.0)
                else:
                    stop = queue = None
                cpu_before = time.process_time()
                wall_start = time.perf_counter()
                walls = []
                for index in range(cycles):
                    clock.advance(1.0)
                    transport.words[0x048D] = 2300 + (index % 20) * 5
                    began = time.perf_counter()
                    owner.run_cycle()
                    walls.append((time.perf_counter() - began) * 1000.0)
                wall = time.perf_counter() - wall_start
                cpu_ms = (time.process_time() - cpu_before) * 1000.0
                if owner.runtime is not None:
                    owner.runtime.flush(timeout=5.0)
                viewer_stats = None
                if child is not None:
                    stop.set()
                    child.join(timeout=10.0)
                    if child.is_alive():
                        child.terminate()
                        child.join(timeout=2.0)
                    viewer_stats = queue.get(timeout=2.0) if not queue.empty() \
                        else None
                ordered = sorted(walls)
                results[mode] = {
                    "retention": retention,
                    "cycles": cycles,
                    "cycle_ms_avg": round(statistics.mean(walls), 3),
                    "cycle_ms_p50": round(statistics.median(walls), 3),
                    "cycle_ms_p95": round(
                        ordered[max(0, int(len(ordered) * 0.95) - 1)], 3),
                    "cycle_ms_max": round(max(walls), 3),
                    "cpu_ms": round(cpu_ms, 1),
                    "cpu_pct_one_core": round(
                        cpu_ms / (wall * 1000.0) * 100.0, 2),
                    "viewer_load": viewer_stats,
                }
            finally:
                if child is not None and child.is_alive():
                    child.terminate()
                    child.join(timeout=2.0)
                if api is not None:
                    api.stop()
                owner.close()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "section", nargs="?", default="all",
        choices=["owner", "viewer", "render", "concurrent", "all"])
    parser.add_argument("--cycles", type=int, default=3600)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    results = {"synthetic": True, "cycles": args.cycles}
    if args.section in ("owner", "all"):
        results["owner"] = run_owner_section(args.cycles)
    if args.section in ("viewer", "all"):
        results["viewer"] = run_viewer_section(args.cycles)
    if args.section in ("render", "all"):
        results["render"] = run_render_section()
    if args.section in ("concurrent", "all"):
        results["concurrent"] = run_concurrent_section(
            min(300, args.cycles))
    text = json.dumps(results, indent=2)
    if args.output is not None:
        args.output.write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
