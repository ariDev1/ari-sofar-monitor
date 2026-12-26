"""Phase 8.2C NET-02/NET-04/RES-01 synthetic Viewer cache/resource tests.

All fixtures are synthetic/offline: temporary databases, fake snapshot/history
providers and loopback aiohttp test servers.  No production service, database,
config, serial port, gateway, inverter or network endpoint is touched.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import gc
import json
import os
from pathlib import Path
import threading
import time
import tracemalloc

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import CommunicationInterface, Device, Settings
from ari_sofar.local_acquisition.client import SnapshotClientError
from ari_sofar.local_acquisition.recorder import HISTORY_CONTRACT
from ari_sofar.storage import Store
from ari_sofar.web import snapshot_views
from ari_sofar.web.application import create_app
from ari_sofar.web.snapshot_views import (
    fetch_snapshot_for_device, project_latest_for_device,
    snapshot_cache_stats, snapshot_to_latest,
)

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner,
)

V06 = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")


@pytest.fixture(autouse=True)
def _clean_snapshot_cache():
    snapshot_views.reset_snapshot_cache()
    yield
    snapshot_views.reset_snapshot_cache()


def _device(tmp_path: Path, *, device_id: str = "inverter_home",
            port: int = 18082, poll_interval: float = 1.0,
            token_file: Path | None = None) -> Device:
    token = token_file or (tmp_path / f"{device_id}.token")
    token.write_text("synthetic-snapshot-token")
    token.chmod(0o600)
    return Device(
        id=device_id, name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=port, token_file=str(token),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", poll_interval=poll_interval,
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=port, token_file=str(token), use_tls=False,
            network_timeout_s=4.0),))


def _fresh_snapshot(tmp_path: Path) -> dict:
    clock = FakeClock()
    transport = FakeReadTransport()
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir(parents=True, exist_ok=True)
    owner, _ = _owner(owner_dir, transport, clock)
    try:
        snapshot = owner.run_cycle()
    finally:
        owner.close()
    snapshot = copy.deepcopy(snapshot)
    now = datetime.now(timezone.utc)
    snapshot["generated_at"] = now.isoformat()
    snapshot["cycle_started_at"] = (now - timedelta(seconds=1)).isoformat()
    snapshot["cycle_completed_at"] = now.isoformat()
    for block in snapshot["blocks"].values():
        if isinstance(block, dict) and block.get("outcome") == "success":
            block["request_started_at"] = (
                now - timedelta(seconds=1)).isoformat()
            block["response_received_at"] = now.isoformat()
            block["fresh"] = True
    return snapshot


def _settings(tmp_path: Path, device: Device) -> Settings:
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    return Settings(
        database=str(database),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)


class _FakeClient:
    def __init__(self, provider):
        self.provider = provider
        self.close_calls = 0
        self.closed = False

    def fetch_snapshot(self):
        return self.provider.fetch_snapshot()

    def fetch_history(self, **kwargs):
        return self.provider.fetch_history(**kwargs)

    def status(self):
        return self.provider.status()

    def close(self):
        self.close_calls += 1
        self.closed = True


class _FakeSnapshotProvider:
    def __init__(self, snapshot, *, history_handler=None,
                 fetch_delay: float = 0.0):
        self.snapshot = snapshot
        self.snapshot_bytes = len(json.dumps(
            snapshot, separators=(",", ":")).encode("utf-8"))
        self.fetch_calls = 0
        self.fetch_bytes = 0
        self.history_calls: list[dict] = []
        self.status_calls = 0
        self.fetch_delay = float(fetch_delay)
        self.fail: Exception | None = None
        self.history_handler = history_handler

    def fetch_snapshot(self):
        self.fetch_calls += 1
        self.fetch_bytes += self.snapshot_bytes
        if self.fetch_delay:
            time.sleep(self.fetch_delay)
        if self.fail is not None:
            raise self.fail
        return self.snapshot

    def fetch_history(self, **kwargs):
        self.history_calls.append(dict(kwargs))
        if self.history_handler is not None:
            return self.history_handler(kwargs)
        return {
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": True,
            "samples": [], "has_more": False, "next_after": None,
            "next_cursor": None, "resolution": "minute",
            "start": kwargs.get("start"), "end": kwargs.get("end"),
            "channels": kwargs.get("channels"), "count": 0,
        }

    def status(self):
        self.status_calls += 1
        return {"recording": {"mode": "summaries"}, "read_only": True}


def _install_fake_client(monkeypatch, *, provider=None,
                         providers_by_id=None, providers_by_port=None):
    created = []

    def factory(address="127.0.0.1", *, port=18082, token=None,
                token_file=None, use_tls=False, ca_file=None,
                network_timeout_s=4.0, max_response_bytes=None):
        selected = None
        if providers_by_id is not None:
            # The fake client is created per device key; inspect token_file
            # or port to select the matching synthetic provider.
            for candidate_id, candidate in providers_by_id.items():
                if str(token_file or "").endswith(f"{candidate_id}.token"):
                    selected = candidate
                    break
        if selected is None and providers_by_port is not None:
            selected = providers_by_port[int(port)]
        if selected is None:
            selected = provider
        client = _FakeClient(selected)
        created.append(client)
        return client

    monkeypatch.setattr(snapshot_views, "SnapshotClient", factory)
    if providers_by_id is not None:
        def device_factory(device):
            client = _FakeClient(providers_by_id[str(device.id)])
            created.append(client)
            return client

        monkeypatch.setattr(snapshot_views, "snapshot_client_for_device",
                            device_factory)
    return created


def _summary_history_handler(kwargs):
    channels = list(kwargs.get("channels") or [])
    start_raw = kwargs.get("start")
    end_raw = kwargs.get("end")
    if not start_raw or not end_raw:
        return {
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": True,
            "samples": [], "has_more": False, "next_after": None,
            "next_cursor": None, "resolution": "minute",
            "start": start_raw, "end": end_raw, "channels": channels,
            "count": 0,
        }
    start = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
    end = datetime.fromisoformat(str(end_raw).replace("Z", "+00:00"))
    duration = (end - start).total_seconds()
    deltas = {
        "integrated_battery_net_wh": 1.0,
        "integrated_pcu_1_lv_net_wh": 0.4,
        "integrated_pcu_2_lv_net_wh": 0.2,
    }
    samples = []
    for channel in channels:
        if channel == "battery1_soc":
            midpoint = start + timedelta(seconds=duration / 2.0)
            samples.append({
                "measurement_id": 90, "device_id": "inverter_home",
                "name": channel, "value": 72.0, "unit": "raw",
                "quality": "summary_complete", "outcome": "success",
                "fresh": True, "recorded_at": midpoint.isoformat(),
                "response_received_at": midpoint.isoformat(),
                "covered_seconds": duration,
                "expected_seconds": duration, "gap_count": 0,
                "first_value": 70.0, "last_value": 75.0, "first": 70.0,
                "last": 75.0, "min": 70.0, "max": 75.0,
                "sample_count": int(duration), "resolution": "minute",
                "source": "omarchy_summary",
            })
            continue
        if channel in deltas:
            samples.append({
                "measurement_id": 10 + len(samples),
                "device_id": "inverter_home", "name": channel,
                "value": 100.0, "unit": "Wh", "delta_wh": deltas[channel],
                "quality": "summary_complete", "outcome": "success",
                "fresh": True, "recorded_at": start.isoformat(),
                "response_received_at": start.isoformat(),
                "delta_start_at": start.isoformat(),
                "delta_end_at": end.isoformat(),
                "covered_seconds": duration,
                "expected_seconds": duration, "gap_count": 0,
                "sample_count": int(duration), "resolution": "minute",
                "source": "omarchy_summary",
                "integration_basis": "exact_sample_bounded",
                "semantic_status": "calculated",
            })
    return {
        "contract": HISTORY_CONTRACT, "read_only": True,
        "physical_write_capability": False, "online": True,
        "samples": samples, "has_more": False, "next_after": None,
        "next_cursor": None, "resolution": "minute",
        "start": start_raw, "end": end_raw, "channels": channels,
        "count": len(samples),
    }


# -- NET-02 cache/single-flight/TTL/failure/device isolation ------------------


def test_snapshot_cache_single_flight_ttl_and_failure_backoff(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=0.5)
    provider = _FakeSnapshotProvider(
        _fresh_snapshot(tmp_path), fetch_delay=0.55)
    _install_fake_client(monkeypatch, provider=provider)

    async def check():
        first = await asyncio.gather(*(
            fetch_snapshot_for_device(device) for _ in range(5)))
        assert provider.fetch_calls == 1
        assert all(item["sequence"] == first[0]["sequence"]
                   for item in first)
        stats = snapshot_cache_stats(device)[0]
        assert stats["fetch_attempts"] == 1
        assert stats["singleflight_joins"] >= 1
        assert stats["cached"] is True
        # Slower than TTL fetch still receives full TTL after completion.
        immediate = await fetch_snapshot_for_device(device)
        assert immediate["sequence"] == first[0]["sequence"]
        assert provider.fetch_calls == 1
        assert snapshot_cache_stats(device)[0]["cache_hits"] >= 1

        await asyncio.sleep(0.55)
        refreshed = await fetch_snapshot_for_device(device)
        assert refreshed["sequence"] == first[0]["sequence"]
        assert provider.fetch_calls == 2

        # Failure after expiry raises explicitly, clears the stale snapshot,
        # and coalesces concurrent requests during a bounded negative backoff.
        provider.fail = SnapshotClientError(
            "synthetic snapshot unavailable", category="snapshot_unavailable")
        await asyncio.sleep(0.55)
        results = await asyncio.gather(*(
            fetch_snapshot_for_device(device) for _ in range(4)),
            return_exceptions=True)
        assert all(isinstance(item, SnapshotClientError)
                   for item in results)
        assert provider.fetch_calls == 3
        stats = snapshot_cache_stats(device)[0]
        assert stats["cached"] is False
        assert stats["negative_backoff_active"] is True
        assert stats["fetch_failures"] == 1
        assert stats["negative_hits"] >= 1

        await asyncio.sleep(0.55)
        provider.fail = None
        recovered = await fetch_snapshot_for_device(device)
        assert recovered["sequence"] == first[0]["sequence"]
        assert provider.fetch_calls == 4
        assert snapshot_cache_stats(device)[0]["consecutive_failures"] == 0

    asyncio.run(check())


def test_snapshot_cache_invalidates_when_source_clock_advances(
        tmp_path, monkeypatch):
    """A stepped/simulated source clock cannot be served from a stale TTL."""
    device = _device(tmp_path, poll_interval=1.0)
    first_snapshot = _fresh_snapshot(tmp_path)
    provider = _FakeSnapshotProvider(first_snapshot)
    _install_fake_client(monkeypatch, provider=provider)
    clock = {"now": datetime.now(timezone.utc)}

    class _SteppedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = clock["now"]
            return value if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(snapshot_views, "datetime", _SteppedDateTime)

    async def check():
        first = await fetch_snapshot_for_device(device)
        assert provider.fetch_calls == 1
        # Same wall time and real monotonic time: coalesced cache hit.
        same = await fetch_snapshot_for_device(device)
        assert same["sequence"] == first["sequence"]
        assert provider.fetch_calls == 1
        # Source clock advances while real monotonic time stays inside the
        # TTL; the cache must not serve the previous sequence.
        clock["now"] += timedelta(seconds=2)
        next_snapshot = copy.deepcopy(first_snapshot)
        next_snapshot["sequence"] = int(first_snapshot["sequence"]) + 1
        next_snapshot["generated_at"] = clock["now"].isoformat()
        next_snapshot["cycle_completed_at"] = clock["now"].isoformat()
        provider.snapshot = next_snapshot
        refreshed = await fetch_snapshot_for_device(device)
        assert provider.fetch_calls == 2
        assert refreshed["sequence"] == next_snapshot["sequence"]
        stats = snapshot_cache_stats(device)[0]
        assert stats["cache_hits"] == 1

    asyncio.run(check())


def test_snapshot_cache_isolates_devices_and_bounds_entries(
        tmp_path, monkeypatch):
    device_a = _device(tmp_path, device_id="inverter_home", port=18082)
    device_b = _device(tmp_path, device_id="inverter_other", port=18082)
    snapshot_a = _fresh_snapshot(tmp_path / "a")
    snapshot_b = copy.deepcopy(snapshot_a)
    snapshot_b["device_id"] = "inverter_other"
    snapshot_b["sequence"] = 99
    provider_a = _FakeSnapshotProvider(snapshot_a)
    provider_b = _FakeSnapshotProvider(snapshot_b)
    _install_fake_client(
        monkeypatch,
        providers_by_id={"inverter_home": provider_a,
                         "inverter_other": provider_b})

    async def check():
        a, b = await asyncio.gather(
            fetch_snapshot_for_device(device_a),
            fetch_snapshot_for_device(device_b))
        assert a["device_id"] == "inverter_home"
        assert b["device_id"] == "inverter_other"
        assert b["sequence"] == 99
        assert provider_a.fetch_calls == 1
        assert provider_b.fetch_calls == 1
        stats = snapshot_cache_stats()
        assert len(stats) == 2
        assert {item["device_id"] for item in stats} == {
            "inverter_home", "inverter_other"}

    asyncio.run(check())

    # Bounded registry evicts and closes least-recently used entries.
    cache = snapshot_views.ViewerSnapshotCache(max_entries=2)
    e1 = cache.get_or_create(("k1",), "d1")
    e2 = cache.get_or_create(("k2",), "d2")
    e3 = cache.get_or_create(("k3",), "d3")
    assert e1 is not e2 and e2 is not e3
    assert len(cache.stats()) == 2
    assert all(item["device_id"] != "d1" for item in cache.stats())
    cache.close_all()


# -- Multi-client fetch-rate, payload bytes, event-loop latency -------------


def test_multi_client_shared_snapshot_fetch_rate_bytes_latency_and_semantics(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    provider = _FakeSnapshotProvider(
        snapshot, history_handler=_summary_history_handler, fetch_delay=0.02)
    created = _install_fake_client(monkeypatch, provider=provider)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)

    async def run_scenario(client, clients: int, duration: float,
                           *, measure_latency: bool = False):
        provider.fetch_calls = 0
        provider.fetch_bytes = 0
        provider.history_calls.clear()
        snapshot_views.reset_snapshot_cache()
        created_before = len(created)
        deadline = time.perf_counter() + duration
        request_count = 0
        balance_count = 0
        latest_payload = None
        diagnostics_payload = None
        balance_payload = None
        registry_payload = None

        async def get(path, *, parse: bool = False):
            async with client.get(path) as response:
                status = response.status
                data = await response.json() if parse else await response.read()
            # aiohttp TestClient retains every ClientResponse for later
            # assertions; real clients do not.  Release that test-harness
            # retention so memory/byte measurements reflect the app/cache.
            if hasattr(client, "_responses"):
                client._responses.clear()
            return status, data

        async def worker(index: int):
            nonlocal request_count, balance_count
            nonlocal latest_payload, diagnostics_payload, balance_payload
            nonlocal registry_payload
            cycle = 0
            while time.perf_counter() < deadline:
                status, data = await get(
                    "/api/v1/devices/inverter_home/latest",
                    parse=index == 0 and latest_payload is None)
                assert status == 200
                if index == 0 and latest_payload is None:
                    latest_payload = data
                request_count += 1
                status, data = await get(
                    "/api/v1/devices/inverter_home/diagnostics",
                    parse=index == 0 and diagnostics_payload is None)
                assert status == 200
                if index == 0 and diagnostics_payload is None:
                    diagnostics_payload = data
                request_count += 1
                status, data = await get(
                    "/api/v1/devices", parse=index == 0 and
                    registry_payload is None)
                assert status == 200
                if index == 0 and registry_payload is None:
                    registry_payload = data
                request_count += 1
                status, data = await get(
                    "/api/v1/devices/inverter_home/"
                    "battery-energy-balance?window_s=60",
                    parse=index == 0 and balance_payload is None)
                assert status == 200
                if index == 0 and balance_payload is None:
                    balance_payload = data
                request_count += 1
                balance_count += 1
                cycle += 1
                if cycle % 4 == 0:
                    await asyncio.sleep(0.005)

        latencies: list[float] = []
        stop_heartbeat = asyncio.Event()

        async def heartbeat():
            last = time.perf_counter()
            while not stop_heartbeat.is_set():
                await asyncio.sleep(0.005)
                now = time.perf_counter()
                latencies.append((now - last) * 1000.0)
                last = now

        heartbeat_task = None
        if measure_latency:
            heartbeat_task = asyncio.create_task(heartbeat())
        started = time.perf_counter()
        await asyncio.gather(*(worker(index) for index in range(clients)))
        elapsed = max(0.001, time.perf_counter() - started)
        if heartbeat_task is not None:
            stop_heartbeat.set()
            await heartbeat_task
        return {
            "fetch_calls": provider.fetch_calls,
            "fetch_bytes": provider.fetch_bytes,
            "snapshot_bytes": provider.snapshot_bytes,
            "history_calls": len(provider.history_calls),
            "request_count": request_count,
            "balance_count": balance_count,
            "elapsed": elapsed,
            "latencies": latencies,
            "latest": latest_payload,
            "diagnostics": diagnostics_payload,
            "balance": balance_payload,
            "registry": registry_payload,
            "created_in_scenario": len(created) - created_before,
        }

    async def check():
        async with TestClient(TestServer(app)) as client:
            single = await run_scenario(client, 1, 1.35)
            multi = await run_scenario(client, 5, 1.35,
                                       measure_latency=True)
            assert single["request_count"] >= 4
            assert multi["request_count"] >= 100
            assert multi["balance_count"] == multi["history_calls"]
            for result in (single, multi):
                rate = result["fetch_calls"] / result["elapsed"]
                assert rate <= 2.0, result
                assert result["fetch_calls"] <= 3, result
                assert result["fetch_bytes"] == (
                    result["fetch_calls"] * result["snapshot_bytes"])
                # Uncached linear baseline would fetch once per request.
                assert result["fetch_bytes"] * 20 < (
                    result["request_count"] * result["snapshot_bytes"])
            # Five concurrent clients do not multiply Viewer->Omarchy bytes.
            assert multi["fetch_bytes"] <= (
                single["fetch_bytes"] + multi["snapshot_bytes"])
            assert multi["fetch_bytes"] < (
                multi["request_count"] * multi["snapshot_bytes"] / 20)
            # Every balance refresh used one combined energy+SOC query.
            for kwargs in provider.history_calls:
                channels = set(kwargs.get("channels") or [])
                assert channels == {
                    "integrated_battery_net_wh",
                    "integrated_pcu_1_lv_net_wh",
                    "integrated_pcu_2_lv_net_wh",
                    "battery1_soc",
                }
                assert kwargs.get("include_raw") is False
            # Snapshot projection/decoding is offloaded; event loop stays live.
            latencies = sorted(multi["latencies"])
            assert len(latencies) > 20
            p95 = latencies[int(len(latencies) * 0.95) - 1]
            assert p95 < 100.0, p95
            # Contract semantics unchanged under shared cached snapshot.
            latest = multi["latest"]
            assert latest["cycle"]["cycle_id"].startswith("omarchy:")
            measurements = {item["name"]: item
                            for item in latest["measurements"]}
            assert measurements["battery1_power"]["value"] == 100.0
            assert measurements["battery1_power"]["fresh"] is True
            assert measurements["battery1_power"]["decode_outcome"] == "success"
            assert latest["snapshot"]["persistence"] == "ram_only"
            assert latest["snapshot"]["read_only"] is True
            assert latest["snapshot"]["physical_write_capability"] is False
            assert latest["projection_validation"]["decode_withheld"] is False
            diagnostics = multi["diagnostics"]
            assert diagnostics["fresh"] is True
            assert diagnostics["freshness_source"] == "omarchy_ram_snapshot"
            assert diagnostics["has_history"] is True
            assert "snapshot_error" not in diagnostics
            assert diagnostics["recent_failed_requests"] == 0
            balance = multi["balance"]
            assert balance["contract"] == "battery_energy_balance_v1"
            assert balance["source"]["snapshot_error"] is None
            assert balance["source"]["history_error"] is None
            assert balance["source"]["pcu_projection_error"] is None
            assert balance["source"]["history_pagination"]["complete"] is True
            registry = multi["registry"]
            home = next(item for item in registry["devices"]
                        if item["id"] == "inverter_home")
            assert home["communication"]["last_success_at"]
            # Persistent pooled clients: one snapshot client, one history
            # client across all multi-client requests in each scenario.
            assert single["created_in_scenario"] <= 2
            assert multi["created_in_scenario"] <= 2
            p95_ms = round(p95, 2)
            print(
                "phase8_2c_multi_client "
                f"fetch_calls_1={single['fetch_calls']} "
                f"fetch_calls_5={multi['fetch_calls']} "
                f"requests_5={multi['request_count']} "
                f"provider_bytes_1={single['fetch_bytes']} "
                f"provider_bytes_5={multi['fetch_bytes']} "
                f"snapshot_bytes={multi['snapshot_bytes']} "
                f"fetch_rate_5={multi['fetch_calls'] / multi['elapsed']:.3f}/s "
                f"event_loop_p95_ms={p95_ms} "
                f"clients_created_per_scenario="
                f"{single['created_in_scenario']}/"
                f"{multi['created_in_scenario']}")

    asyncio.run(check())


# -- NET-02 balance snapshot reuse + NET-04 combined query/cursors -----------


def test_balance_reuses_shared_snapshot_and_combines_history_query(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    provider = _FakeSnapshotProvider(
        snapshot, history_handler=_summary_history_handler)
    _install_fake_client(monkeypatch, provider=provider)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    end = now
    start = end - timedelta(seconds=60)

    async def check():
        async with TestClient(TestServer(app)) as client:
            params = {"start": start.isoformat(), "end": end.isoformat()}
            balance = await (await client.get(
                "/api/v1/devices/inverter_home/battery-energy-balance",
                params=params)).json()
            assert balance["contract"] == "battery_energy_balance_v1"
            assert balance["source"]["snapshot_error"] is None
            assert balance["source"]["history_error"] is None
            assert balance["source"]["pcu_projection_error"] is None
            assert balance["source"]["history_pagination"]["complete"] is True
            assert balance["energy"]["integrated_inverter_battery_net_wh"][
                "available"] is True
            assert balance["energy"]["integrated_inverter_battery_net_wh"][
                "value"] == pytest.approx(1.0)
            assert balance["energy"]["combined_pcu_lv_net_wh"][
                "available"] is True
            assert balance["energy"]["apparent_energy_residual_wh"][
                "available"] is True
            assert balance["energy"]["soc_change_pp"]["value"] == \
                pytest.approx(5.0)
            assert provider.fetch_calls == 1
            assert len(provider.history_calls) == 1
            requested = set(provider.history_calls[0]["channels"])
            assert requested == {
                "integrated_battery_net_wh",
                "integrated_pcu_1_lv_net_wh",
                "integrated_pcu_2_lv_net_wh",
                "battery1_soc",
            }
            latest = await client.get(
                "/api/v1/devices/inverter_home/latest")
            assert latest.status == 200
            # Balance and latest shared the same cached snapshot fetch.
            assert provider.fetch_calls == 1
            # Snapshot projection equals the direct reference projection.
            reference = snapshot_to_latest(snapshot, device, V06)
            payload = await latest.json()
            assert payload["cycle"] == reference["cycle"]
            assert payload["snapshot"]["provenance"] == \
                reference["snapshot"]["provenance"]
            assert payload["measurements"] == reference["measurements"]

    asyncio.run(check())


def test_balance_combined_query_falls_back_for_raw_ram_energy_semantics(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    calls = []

    def handler(kwargs):
        calls.append(dict(kwargs))
        channels = set(kwargs.get("channels") or [])
        start = datetime.fromisoformat(kwargs["start"])
        end = datetime.fromisoformat(kwargs["end"])
        if channels == {"battery1_soc"}:
            return {
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False, "online": True,
                "samples": [{
                    "measurement_id": 5, "name": "battery1_soc",
                    "value": 72.0, "quality": "fresh_success",
                    "outcome": "success", "fresh": True,
                    "recorded_at": (start + (end - start) / 2).isoformat(),
                    "response_received_at": (
                        start + (end - start) / 2).isoformat(),
                }],
                "has_more": False, "next_after": None, "next_cursor": None,
                "resolution": "raw_ram", "start": kwargs["start"],
                "end": kwargs["end"], "channels": list(channels),
                "count": 1,
            }
        if "battery1_soc" in channels:
            # RAM-ring response carries SOC but no integrated energy rows.
            midpoint = start + (end - start) / 2
            return {
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False, "online": True,
                "samples": [{
                    "measurement_id": 5, "name": "battery1_soc",
                    "value": 72.0, "quality": "summary_complete",
                    "outcome": "success", "fresh": True,
                    "covered_seconds": (end - start).total_seconds(),
                    "expected_seconds": (end - start).total_seconds(),
                    "gap_count": 0, "first_value": 70.0,
                    "last_value": 75.0, "first": 70.0, "last": 75.0,
                    "recorded_at": midpoint.isoformat(),
                    "response_received_at": midpoint.isoformat(),
                }],
                "has_more": False, "next_after": None, "next_cursor": None,
                "resolution": "raw_ram", "start": kwargs["start"],
                "end": kwargs["end"], "channels": list(channels),
                "count": 1,
            }
        return _summary_history_handler(kwargs)

    provider = _FakeSnapshotProvider(snapshot, history_handler=handler)
    _install_fake_client(monkeypatch, provider=provider)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(seconds=60)

    async def check():
        async with TestClient(TestServer(app)) as client:
            payload = await (await client.get(
                "/api/v1/devices/inverter_home/battery-energy-balance",
                params={"start": start.isoformat(),
                        "end": end.isoformat()})).json()
            assert payload["source"]["history_error"] is None
            assert payload["source"]["history_pagination"]["complete"] is True
            assert payload["energy"]["integrated_inverter_battery_net_wh"][
                "available"] is True
            assert payload["energy"]["soc_change_pp"]["available"] is True
            assert len(calls) == 2
            assert set(calls[0]["channels"]) == {
                "integrated_battery_net_wh",
                "integrated_pcu_1_lv_net_wh",
                "integrated_pcu_2_lv_net_wh",
                "battery1_soc",
            }
            assert set(calls[1]["channels"]) == {
                "integrated_battery_net_wh",
                "integrated_pcu_1_lv_net_wh",
                "integrated_pcu_2_lv_net_wh",
            }

    asyncio.run(check())


def test_local_history_route_incremental_cursors_channels_and_payload_bounds(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=5)
    raw_words = list(range(64))
    all_samples = []
    for index in range(1, 6):
        all_samples.append({
            "measurement_id": index, "device_id": "inverter_home",
            "name": "battery1_power" if index % 2 else "battery1_soc",
            "value": float(100 + index),
            "unit": "W" if index % 2 else "raw",
            "quality": "fresh_success", "outcome": "success",
            "fresh": True,
            "recorded_at": (start + timedelta(seconds=index)).isoformat(),
            "response_received_at": (
                start + timedelta(seconds=index)).isoformat(),
            "raw_words": list(raw_words),
            "catalogue_id": "catalogue", "catalogue_version": "1",
            "decoder_version": "decoder",
        })

    def history_handler(kwargs):
        channels = kwargs.get("channels")
        after = kwargs.get("after")
        limit = int(kwargs.get("limit") or 1000)
        filtered = [
            copy.deepcopy(sample) for sample in all_samples
            if (not channels or sample["name"] in channels)
            and (after is None or sample["measurement_id"] > after)]
        page = filtered[:limit]
        has_more = len(filtered) > len(page)
        next_after = page[-1]["measurement_id"] if has_more and page else None
        next_cursor = (
            f"{page[-1]['recorded_at']}|{next_after}"
            if next_after is not None else None)
        return {
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": True,
            "device_id": "inverter_home", "start": kwargs.get("start"),
            "end": kwargs.get("end"), "channels": kwargs.get("channels"),
            "limit": limit, "after": after,
            "samples": page, "has_more": has_more,
            "next_after": next_after, "next_cursor": next_cursor,
            "resolution": "minute", "count": len(page),
        }

    provider = _FakeSnapshotProvider(snapshot, history_handler=history_handler)
    created = _install_fake_client(monkeypatch, provider=provider)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)
    query = {
        "start": start.isoformat(), "end": end.isoformat(),
        "channel": "battery1_power", "limit": "2",
    }

    async def check():
        async with TestClient(TestServer(app)) as client:
            url = "/api/v1/devices/inverter_home/local-history"
            first = await (await client.get(url, params=query)).json()
            assert first["online"] is True
            assert first["read_only"] is True
            assert first["physical_write_capability"] is False
            assert first["viewer_source"] == "local_acquisition_history"
            assert first["contract"] == HISTORY_CONTRACT
            assert first["incremental"] is False and first["after"] is None
            assert [sample["measurement_id"] for sample in first["samples"]] \
                == [1, 3]
            assert all(sample["name"] == "battery1_power"
                       for sample in first["samples"])
            assert all("raw_words" not in sample
                       for sample in first["samples"])
            assert first["has_more"] is True
            assert first["next_after"] == 3
            assert first["next_cursor"] == \
                f"{(start + timedelta(seconds=3)).isoformat()}|3"
            assert first["resolution"] == "minute"
            assert first["start"] == start.isoformat()
            assert first["end"] == end.isoformat()
            assert provider.history_calls[0]["include_raw"] is False
            assert provider.history_calls[0]["channels"] == [
                "battery1_power"]

            # Composite next_cursor accepted through cursor= without repeats.
            second = await (await client.get(url, params={
                **query, "cursor": first["next_cursor"]})).json()
            assert [sample["measurement_id"]
                    for sample in second["samples"]] == [5]
            assert second["has_more"] is False
            assert second["next_after"] is None
            assert second["next_cursor"] is None
            assert second["incremental"] is True and second["after"] == 3
            ids = [sample["measurement_id"] for sample in
                   first["samples"] + second["samples"]]
            assert len(ids) == len(set(ids))

            # after= alias and multi-channel filter.
            both = await (await client.get(url, params={
                "start": start.isoformat(), "end": end.isoformat(),
                "channels": "battery1_power,battery1_soc", "limit": "10",
                "after": "2"})).json()
            assert [sample["measurement_id"]
                    for sample in both["samples"]] == [3, 4, 5]
            assert {sample["name"] for sample in both["samples"]} == {
                "battery1_power", "battery1_soc"}
            assert all(sample["measurement_id"] > 2
                       for sample in both["samples"])
            assert provider.history_calls[-1]["channels"] == [
                "battery1_power", "battery1_soc"]
            assert provider.history_calls[-1]["start"] == start.isoformat()
            assert provider.history_calls[-1]["end"] == end.isoformat()

            with_raw = await (await client.get(url, params={
                **query, "include_raw": "1"})).json()
            assert with_raw["samples"][0]["raw_words"] == raw_words
            assert len(json.dumps(with_raw).encode("utf-8")) > \
                len(json.dumps(first).encode("utf-8"))
            # Payload stays bounded: no 64-word raw arrays without opt-in.
            assert "raw_words" not in json.dumps(first)

            bad = await client.get(url, params={**query, "after": "bad"})
            assert bad.status == 400
            negative = await client.get(url, params={**query, "cursor": "-1"})
            assert negative.status == 400
            # One persistent history client handles every page/request.
            assert len(created) == 1
            assert created[0].close_calls == 0
            assert len(provider.history_calls) == 4
            assert provider.fetch_calls == 0

    asyncio.run(check())
    # Application shutdown closes cached persistent connections.
    assert all(item.closed for item in created)
    # Reset helper also closes any remaining test cache clients.
    snapshot_views.reset_snapshot_cache()


# -- Stale snapshot visibility and projection offload ------------------------


def test_cached_stale_snapshot_keeps_explicit_stale_state(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    old = datetime.now(timezone.utc) - timedelta(seconds=30)
    snapshot["generated_at"] = old.isoformat()
    snapshot["cycle_started_at"] = (
        old - timedelta(seconds=1)).isoformat()
    snapshot["cycle_completed_at"] = old.isoformat()
    provider = _FakeSnapshotProvider(snapshot)
    _install_fake_client(monkeypatch, provider=provider)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)

    async def check():
        async with TestClient(TestServer(app)) as client:
            first = await (await client.get(
                "/api/v1/devices/inverter_home/diagnostics")).json()
            second = await (await client.get(
                "/api/v1/devices/inverter_home/diagnostics")).json()
            assert provider.fetch_calls == 1
            for payload in (first, second):
                assert payload["fresh"] is False
                assert payload["age_seconds"] >= 29.0
                assert payload["snapshot_generated_at"] == old.isoformat()
                assert payload["freshness_source"] == "omarchy_ram_snapshot"
            latest = await (await client.get(
                "/api/v1/devices/inverter_home/latest")).json()
            assert latest["snapshot"]["generated_at"] == old.isoformat()
            assert latest["cycle"]["completed_at"] == old.isoformat()
            assert provider.fetch_calls == 1

    asyncio.run(check())


def test_projection_cache_refreshes_republished_pcu_fields_same_sequence(
        tmp_path):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    snapshot["pcu_dual"] = {
        "enabled": True, "contract": "ari_sofar_pcu_dual_acquisition_v1",
        "blocked_reason": None, "modules": {},
    }

    async def check():
        first = await project_latest_for_device(device, snapshot, V06)
        assert first["pcu_dual"]["blocked_reason"] is None
        updated = copy.deepcopy(snapshot)
        updated["pcu_dual"]["blocked_reason"] = "republished_blocker"
        second = await project_latest_for_device(device, updated, V06)
        assert second["pcu_dual"]["blocked_reason"] == "republished_blocker"
        stats = snapshot_cache_stats(device)[0]
        assert stats["projection_builds"] >= 2

    asyncio.run(check())


def test_snapshot_projection_and_diagnostics_offloaded_from_event_loop(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    provider = _FakeSnapshotProvider(snapshot)
    _install_fake_client(monkeypatch, provider=provider)
    real_latest = snapshot_views.snapshot_to_latest
    real_diagnostics = snapshot_views.snapshot_to_diagnostics

    def slow_latest(*args, **kwargs):
        time.sleep(0.12)
        return real_latest(*args, **kwargs)

    def slow_diagnostics(*args, **kwargs):
        time.sleep(0.12)
        return real_diagnostics(*args, **kwargs)

    monkeypatch.setattr(snapshot_views, "snapshot_to_latest", slow_latest)
    monkeypatch.setattr(snapshot_views, "snapshot_to_diagnostics",
                        slow_diagnostics)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)

    async def check():
        async with TestClient(TestServer(app)) as client:
            latencies = []
            stop = asyncio.Event()

            async def heartbeat():
                last = time.perf_counter()
                while not stop.is_set():
                    await asyncio.sleep(0.005)
                    now = time.perf_counter()
                    latencies.append((now - last) * 1000.0)
                    last = now

            task = asyncio.create_task(heartbeat())
            started = time.perf_counter()
            latest = await client.get("/api/v1/devices/inverter_home/latest")
            diagnostics = await client.get(
                "/api/v1/devices/inverter_home/diagnostics")
            elapsed = time.perf_counter() - started
            stop.set()
            await task
            assert latest.status == 200 and diagnostics.status == 200
            assert elapsed >= 0.20, elapsed
            assert max(latencies) < 80.0, max(latencies)
            assert (await latest.json())["cycle"]["cycle_id"].startswith(
                "omarchy:")
            assert (await diagnostics.json())["freshness_source"] == \
                "omarchy_ram_snapshot"
            print(
                "phase8_2c_offload "
                f"elapsed_s={elapsed:.3f} "
                f"event_loop_max_ms={max(latencies):.2f}")

    asyncio.run(check())


# -- RES-01 bounded memory plateau, threads and file descriptors -------------


def _rss_kb():
    try:
        with open("/proc/self/status", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        return None
    return None


def _fd_count():
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return None


def test_repeated_requests_memory_plateau_no_thread_or_fd_leak(
        tmp_path, monkeypatch):
    device = _device(tmp_path, poll_interval=1.0)
    snapshot = _fresh_snapshot(tmp_path)
    provider = _FakeSnapshotProvider(
        snapshot, history_handler=_summary_history_handler)
    created = _install_fake_client(monkeypatch, provider=provider)
    settings = _settings(tmp_path, device)
    app = create_app(settings, {"inverter_home": V06}, settings.database,
                     start_workers=False)

    async def check():
        async with TestClient(TestServer(app)) as client:
            async def get(path):
                async with client.get(path) as response:
                    status = response.status
                    await response.read()
                # TestClient retains ClientResponse objects for assertions;
                # clear that harness-only retention to measure app/cache memory.
                if hasattr(client, "_responses"):
                    client._responses.clear()
                return status

            async def warmup():
                for _ in range(25):
                    assert await get(
                        "/api/v1/devices/inverter_home/latest") == 200
                    assert await get(
                        "/api/v1/devices/inverter_home/diagnostics") == 200
                    assert await get(
                        "/api/v1/devices/inverter_home/"
                        "battery-energy-balance?window_s=60") == 200
                # Exercise executor concurrency once before the baseline so
                # worker threads are already initialized.
                await asyncio.gather(
                    get("/api/v1/devices/inverter_home/latest"),
                    get("/api/v1/devices/inverter_home/diagnostics"),
                    get("/api/v1/devices/inverter_home/"
                        "battery-energy-balance?window_s=60"))

            await warmup()
            gc.collect()
            tracemalloc.start()
            await warmup()
            gc.collect()
            baseline_current, baseline_peak = tracemalloc.get_traced_memory()
            baseline_rss = _rss_kb()
            baseline_threads = threading.active_count()
            baseline_fds = _fd_count()
            fetch_calls_before = provider.fetch_calls
            started = time.perf_counter()

            for index in range(200):
                if index % 2 == 0:
                    status = await get(
                        "/api/v1/devices/inverter_home/latest")
                else:
                    status = await get(
                        "/api/v1/devices/inverter_home/"
                        "battery-energy-balance?window_s=60")
                assert status == 200

            gc.collect()
            elapsed = time.perf_counter() - started
            after_current, after_peak = tracemalloc.get_traced_memory()
            after_rss = _rss_kb()
            after_threads = threading.active_count()
            after_fds = _fd_count()
            tracemalloc.stop()
            growth_bytes = after_current - baseline_current
            rss_growth_kb = (
                after_rss - baseline_rss
                if after_rss is not None and baseline_rss is not None else None)
            # Plateau: bounded growth after 200 repeated requests; no
            # per-request client/cache accumulation (persistent clients only).
            assert growth_bytes < 2_000_000, growth_bytes
            assert growth_bytes < max(250_000, baseline_current * 0.25)
            if rss_growth_kb is not None:
                assert rss_growth_kb < 40_000, rss_growth_kb
            assert after_threads <= baseline_threads + 1
            if after_fds is not None and baseline_fds is not None:
                assert after_fds <= baseline_fds + 2
            assert len(created) <= 2
            fetches_after = provider.fetch_calls - fetch_calls_before
            assert fetches_after <= max(2, int(elapsed * 2.0) + 1)
            print(
                "phase8_2c_memory "
                f"repeats=200 elapsed_s={elapsed:.3f} "
                f"tracemalloc_growth_bytes={growth_bytes} "
                f"tracemalloc_peak_bytes={after_peak} "
                f"rss_growth_kb={rss_growth_kb} "
                f"threads={baseline_threads}->{after_threads} "
                f"fds={baseline_fds}->{after_fds} "
                f"clients_created={len(created)} "
                f"fetches_during_repeats={fetches_after}")

    asyncio.run(check())
    # Verify cache cleanup is bounded and deterministic after app shutdown.
    snapshot_views.reset_snapshot_cache()
    assert len(created) <= 2
    assert all(item.closed for item in created)
