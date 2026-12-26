"""Phase 8.2C WP-05/NET-01/RES-03 synthetic offline regression tests.

No physical serial port, gateway, inverter, production database/config,
service, network device or private evidence is accessed. All transports,
HTTP endpoints and ownership leases are isolated in-memory/loopback fixtures.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import gzip
import http.client
import json
from pathlib import Path
import socket
import threading
import time
import urllib.error
import urllib.request
import zlib

import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.client import (
    SnapshotClient, SnapshotClientError,
)
from ari_sofar.local_acquisition.config import (
    LocalPcuCommissioningConfig, load_local_acquisition_config,
)
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.ownership import (
    AUTONOMOUS_CONTROL, MANUAL_CONTROL,
)
from ari_sofar.storage import Store
from ari_sofar.transport.shared_snapshot import (
    SharedSnapshotTransport, SharedSnapshotTransportError,
)
from test_shared_acquisition import (
    BASE_WORDS, FakeClock, FakeReadTransport, ROOT, _owner,
    _seed_known_pcu_identities, _write_local_config,
)


def _snapshot_payload(clock: FakeClock, sequence: int = 1):
    stamp = clock.wall().isoformat()
    return {
        "contract": "ari_sofar_local_acquisition_snapshot_v1",
        "device_id": "inverter_home",
        "sequence": sequence,
        "generated_at": stamp,
        "read_only": True,
        "physical_write_capability": False,
        "blocks": {
            "ac": {
                "name": "ac", "address": 0x0480, "count": 62,
                "outcome": "success", "fresh": True,
                "raw_words": [1] * 62,
                "request_started_at": stamp,
                "response_received_at": stamp,
                "latency_ms": 1.0, "max_age_s": 60.0,
                "observed_sequence": sequence,
                "provenance": {
                    "source": "local_acquisition",
                    "gateway_channel": "inverter_1",
                    "catalogue_id": "sofar_hyd_g3_v06",
                },
            },
            "pv": {
                "name": "pv", "address": 0x0584, "count": 6,
                "outcome": "success", "fresh": True,
                "raw_words": [2] * 6,
                "request_started_at": stamp,
                "response_received_at": stamp,
                "latency_ms": 1.0, "max_age_s": 60.0,
                "observed_sequence": sequence,
                "provenance": {
                    "source": "local_acquisition",
                    "gateway_channel": "inverter_1",
                    "catalogue_id": "sofar_hyd_g3_v06",
                },
            },
        },
    }


def _full_acquire_snapshot(clock: FakeClock, sequence: int = 1):
    stamp = clock.wall().isoformat()
    blocks = {}
    for name, address, count in (
            ("ac", 0x0480, 62), ("pv", 0x0584, 6),
            ("battery", 0x0604, 6), ("load_mask", 0x0500, 4),
            ("load_total", 0x0504, 1), ("load_l1", 0x050C, 1),
            ("load_l2", 0x0514, 1), ("load_l3", 0x051C, 1)):
        blocks[name] = {
            "name": name, "address": address, "count": count,
            "outcome": "success", "fresh": True,
            "raw_words": [BASE_WORDS.get(address + offset, 0)
                          for offset in range(count)],
            "request_started_at": stamp, "response_received_at": stamp,
            "latency_ms": 1.0, "max_age_s": 60.0,
            "observed_sequence": sequence,
            "provenance": {
                "source": "local_acquisition",
                "gateway_channel": "inverter_1",
                "catalogue_id": "sofar_hyd_g3_v06",
            },
        }
    return {
        "contract": "ari_sofar_local_acquisition_snapshot_v1",
        "device_id": "inverter_home", "sequence": sequence,
        "generated_at": stamp, "read_only": True,
        "physical_write_capability": False, "blocks": blocks,
    }


class _FakeFetchClient:
    def __init__(self, clock: FakeClock, *,
                 latency_s: float = 0.0, timeout_s: float = 0.0,
                 sleep_s: float = 0.0, snapshot_factory=None):
        self.clock = clock
        self.latency_s = latency_s
        self.timeout_s = timeout_s
        self.sleep_s = sleep_s
        self.snapshot_factory = snapshot_factory
        self.fail = False
        self.fetch_count = 0
        self._sequence = 0

    def fetch_snapshot(self):
        self.fetch_count += 1
        if self.sleep_s:
            time.sleep(self.sleep_s)
        if self.fail:
            if self.timeout_s:
                self.clock.advance(self.timeout_s)
            raise SnapshotClientError(
                "snapshot request timeout: synthetic 4s timeout",
                category="snapshot_unavailable")
        if self.latency_s:
            self.clock.advance(self.latency_s)
        self._sequence += 1
        if self.snapshot_factory is not None:
            return self.snapshot_factory(self._sequence)
        return _snapshot_payload(self.clock, self._sequence)

    def request_read(self, *args, **kwargs):
        raise AssertionError("on-demand read not expected")

    def close(self):
        pass


def _shared_device(tmp_path: Path) -> Device:
    token = tmp_path / "snapshot.token"
    if not token.exists():
        token.write_text("api-token")
        token.chmod(0o600)
    return Device(
        id="inverter_home", name="ARI synthetic", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=str(token),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        poll_interval=1.0)


# ---------------------------------------------------------------------------
# ACQ-01 shared_snapshot transport
# ---------------------------------------------------------------------------

def test_acq01_slow_fetch_serves_cache_full_ttl_after_completion(tmp_path):
    clock = FakeClock()
    fake = _FakeFetchClient(clock, latency_s=0.7)
    transport = SharedSnapshotTransport(
        "127.0.0.1", port=18082, client=fake,
        expected_device_id="inverter_home", clock=clock.monotonic,
        wall_clock=clock.wall, snapshot_cache_ttl_s=0.5,
        snapshot_negative_cache_s=0.5)
    try:
        words = transport.read_holding_registers(0x0480, 4)
        assert words == [1, 1, 1, 1]
        assert fake.fetch_count == 1
        # Fetch itself took 0.7s > 0.5s TTL. The cache TTL must start at
        # completion (t=0.7), so t=1.15 (0.45s later) still serves cached data.
        clock.advance(0.45)
        assert transport.read_holding_registers(0x0480, 4) == [1, 1, 1, 1]
        assert fake.fetch_count == 1
        # Past a full TTL after completion (0.7 + 0.55), refresh again.
        clock.advance(0.10)
        transport.read_holding_registers(0x0480, 4)
        assert fake.fetch_count == 2
    finally:
        transport.disconnect()


def test_acq01_single_flight_refresh_and_negative_cache(tmp_path):
    clock = FakeClock()
    fake = _FakeFetchClient(clock, sleep_s=0.08)
    transport = SharedSnapshotTransport(
        "127.0.0.1", port=18082, client=fake,
        expected_device_id="inverter_home", clock=clock.monotonic,
        wall_clock=clock.wall, snapshot_cache_ttl_s=0.5,
        snapshot_negative_cache_s=0.5)
    results: list[list[int]] = []
    errors: list[BaseException] = []

    def reader():
        try:
            results.append(transport.read_holding_registers(0x0480, 4))
        except BaseException as exc:  # pragma: no cover - assertion aid
            errors.append(exc)

    try:
        # Five concurrent readers share one in-flight fetch.
        threads = [threading.Thread(target=reader) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3.0)
        assert not errors
        assert fake.fetch_count == 1
        assert results == [[1, 1, 1, 1]] * 5

        # Expire the success cache, then simulate a 4s timeout failure.
        clock.advance(1.0)
        fake.fail = True
        fake.timeout_s = 4.0
        started = clock.monotonic()
        with pytest.raises(SharedSnapshotTransportError) as excinfo:
            transport.read_holding_registers(0x0480, 4)
        assert excinfo.value.category == "snapshot_unavailable"
        assert clock.monotonic() - started == pytest.approx(4.0)
        assert fake.fetch_count == 2
        # Short negative cache: an immediate retry does not call the client.
        with pytest.raises(SharedSnapshotTransportError) as excinfo:
            transport.read_holding_registers(0x0480, 4)
        assert excinfo.value.category == "snapshot_unavailable"
        assert fake.fetch_count == 2
        # Last successful snapshot/provenance buffer is retained for
        # diagnostics while failed refresh is not served as fresh data.
        diagnostics = transport.diagnostics()
        assert diagnostics["snapshot_sequence"] == 1
        # Recovery after the bounded negative-cache window succeeds.
        fake.fail = False
        fake.timeout_s = 0.0
        clock.advance(0.6)
        assert transport.read_holding_registers(0x0480, 4) == [1, 1, 1, 1]
        assert fake.fetch_count == 3
    finally:
        transport.disconnect()


def test_acq01_failed_snapshot_cycle_single_fetch_preserves_raw_and_recovers(
        tmp_path):
    clock = FakeClock()
    fake = _FakeFetchClient(
        clock, snapshot_factory=lambda seq: _full_acquire_snapshot(clock, seq))
    shared = SharedSnapshotTransport(
        "127.0.0.1", port=18082, client=fake,
        expected_device_id="inverter_home", clock=clock.monotonic,
        wall_clock=clock.wall, snapshot_cache_ttl_s=5.0,
        snapshot_negative_cache_s=0.5)
    device = _shared_device(tmp_path)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    store = Store(tmp_path / "history.sqlite")
    try:
        first_cycle, first_blocks, _ = acquire_cycle(
            device, shared, catalogue, store)
        assert first_blocks
        assert all(block.outcome == "success" for block in first_blocks)
        assert fake.fetch_count == 1
        first_raw = store.db.execute(
            "SELECT name, raw_words_json FROM blocks WHERE cycle_id=? "
            "ORDER BY name", (first_cycle,)).fetchall()
        assert len(first_raw) >= 8
        original_ac = dict(first_raw)["ac"]

        # Expire cache then make the fetch perform a 4s timeout.
        clock.advance(6.0)
        fake.fail = True
        fake.timeout_s = 4.0
        before_fetches = fake.fetch_count
        started = clock.monotonic()
        failed_cycle, failed_blocks, _ = acquire_cycle(
            device, shared, catalogue, store)
        elapsed = clock.monotonic() - started
        # Exactly one failed fetch request; cycle stops after first failure.
        assert fake.fetch_count == before_fetches + 1
        assert elapsed == pytest.approx(4.0)
        assert len(failed_blocks) == 1
        assert failed_blocks[0].name == "ac"
        assert failed_blocks[0].error_category == "snapshot_unavailable"
        # Previous successful raw blocks remain persisted and unchanged.
        preserved = dict(store.db.execute(
            "SELECT name, raw_words_json FROM blocks WHERE cycle_id=?",
            (first_cycle,)).fetchall())
        assert preserved["ac"] == original_ac
        assert json.loads(preserved["battery"]) == [4000, 26, 10, 7, 70, 99]
        # Failed cycle is still recorded explicitly as partial_failure.
        outcome = store.db.execute(
            "SELECT communication_outcome FROM cycles WHERE cycle_id=?",
            (failed_cycle,)).fetchone()[0]
        assert outcome == "partial_failure"

        # Recovery on the next cycle after negative cache/backoff expires.
        fake.fail = False
        fake.timeout_s = 0.0
        clock.advance(1.0)
        recovered_cycle, recovered_blocks, _ = acquire_cycle(
            device, shared, catalogue, store)
        assert recovered_cycle
        assert all(block.outcome == "success" for block in recovered_blocks)
        assert fake.fetch_count >= before_fetches + 2
        assert store.db.execute(
            "SELECT COUNT(*) FROM blocks WHERE cycle_id=?",
            (first_cycle,)).fetchone()[0] == len(first_raw)
    finally:
        store.close()
        shared.disconnect()


def test_acq01_snapshot_transport_lost_preserves_already_read_raw_blocks(
        tmp_path):
    clock = FakeClock()

    class _MixedTransport:
        """First FC03 block succeeds, then snapshot fetch fails once."""

        def __init__(self):
            self.inner = FakeReadTransport()
            self.calls = 0

        def read_holding_registers(self, address, quantity):
            self.calls += 1
            if self.calls == 1:
                return self.inner.read_holding_registers(address, quantity)
            raise SharedSnapshotTransportError(
                "snapshot request timeout", category="snapshot_unavailable")

        def disconnect(self):
            pass

    transport = _MixedTransport()
    device = _shared_device(tmp_path)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    store = Store(tmp_path / "raw_preserved.sqlite")
    try:
        cycle_id, blocks, _ = acquire_cycle(
            device, transport, catalogue, store)
        assert [block.name for block in blocks[:2]] == ["ac", "pv"]
        assert len(blocks) == 2  # stopped after first snapshot_unavailable
        assert blocks[0].outcome == "success"
        assert blocks[1].error_category == "snapshot_unavailable"
        assert transport.calls == 2  # one successful read + one failed fetch
        rows = dict(store.db.execute(
            "SELECT name, raw_words_json FROM blocks WHERE cycle_id=?",
            (cycle_id,)).fetchall())
        assert json.loads(rows["ac"]) == list(blocks[0].raw)
        assert len(json.loads(rows["ac"])) == 62
        assert "pv" in rows
        outcome = store.db.execute(
            "SELECT communication_outcome FROM cycles WHERE cycle_id=?",
            (cycle_id,)).fetchone()[0]
        assert outcome == "partial_failure"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# ACQ-02 immutable completed snapshot publication
# ---------------------------------------------------------------------------

def test_acq02_concurrent_snapshot_reads_during_slow_cycle(tmp_path):
    class _SlowTransport(FakeReadTransport):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.delay_s = 0.1

        def read_holding_registers(self, address, quantity):
            self.entered.set()
            time.sleep(self.delay_s)
            return super().read_holding_registers(address, quantity)

    clock = FakeClock()
    transport = _SlowTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, max_control_blocks_per_cycle=0,
        poll_interval_s=1.0, cycle_budget_s=0.9)
    _seed_known_pcu_identities(owner)
    try:
        # Baseline cycle: 8 essential reads * 0.1s = ~0.8s.
        baseline_started = time.monotonic()
        baseline = owner.run_cycle()
        baseline_duration = time.monotonic() - baseline_started
        assert baseline["sequence"] == 1
        assert baseline_duration >= 0.7
        assert owner.snapshot()["sequence"] == 1

        clock.advance(1.0)
        transport.entered.clear()
        result_holder = {}
        cycle_started = time.monotonic()

        def run_cycle():
            result_holder["snapshot"] = owner.run_cycle()
            result_holder["duration"] = time.monotonic() - cycle_started

        cycle_thread = threading.Thread(target=run_cycle)
        cycle_thread.start()
        assert transport.entered.wait(2.0)
        done = threading.Event()
        latencies: list[float] = []
        observed_sequences: set[int] = set()
        lock = threading.Lock()

        def client_reader():
            while not done.is_set():
                started = time.monotonic()
                snapshot = owner.snapshot()
                elapsed = time.monotonic() - started
                with lock:
                    latencies.append(elapsed)
                    observed_sequences.add(snapshot["sequence"])
                time.sleep(0.01)

        readers = [threading.Thread(target=client_reader) for _ in range(10)]
        for reader in readers:
            reader.start()
        # Let readers exercise the completed buffer while the cycle is still
        # in progress (8 essential reads * 0.1s ~= 0.8s), then stop them.
        time.sleep(0.35)
        assert cycle_thread.is_alive()
        done.set()
        for reader in readers:
            reader.join(2.0)
        cycle_thread.join(4.0)
        assert not cycle_thread.is_alive()
        snapshot_after = result_holder["snapshot"]
        assert snapshot_after["sequence"] == 2
        assert snapshot_after["blocks"]["ac"]["fresh"] is True
        assert snapshot_after["blocks"]["ac"]["raw_words"] is not None
        # During the in-progress cycle only the previous completed sequence is
        # visible; no partial/new-cycle mutation leaks to readers.
        assert observed_sequences == {1}
        assert latencies
        ordered = sorted(latencies)
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        assert p95 < 0.05, (p95, max(latencies), len(latencies))
        assert max(latencies) < 0.10, (max(latencies), len(latencies))
        # Concurrent snapshot readers did not delay the acquisition cycle.
        assert result_holder["duration"] <= baseline_duration + 0.20

        # Returned snapshots are independent copies (no mutation aliasing).
        first_copy = owner.snapshot()
        first_copy["blocks"]["ac"]["raw_words"].append(9999)
        first_copy["blocks"]["ac"]["provenance"]["device_id"] = "mutated"
        first_copy["sequence"] = 999
        second_copy = owner.snapshot()
        assert second_copy["sequence"] == 2
        assert len(second_copy["blocks"]["ac"]["raw_words"]) == 62
        assert second_copy["blocks"]["ac"]["provenance"]["device_id"] == \
            "inverter_home"
        # Dynamic age/freshness still updates without a new cycle.
        clock.advance(owner.config.snapshot_max_age_s + 1.0)
        stale = owner.snapshot()
        assert stale["blocks"]["ac"]["outcome"] == "stale"
        assert stale["blocks"]["ac"]["raw_words"] is None
        assert stale["blocks"]["ac"]["last_success"]["raw_words"] is not None
        assert stale["blocks"]["ac"]["last_success"]["stale"] is True
    finally:
        owner.close()


# ---------------------------------------------------------------------------
# ACQ-03 local API keep-alive/bounded workers + client pool/encoding
# ---------------------------------------------------------------------------

def _start_api(tmp_path, owner, **api_overrides):
    config = replace(owner.config.api, port=0, **api_overrides)
    api = LocalAcquisitionApi(config, owner).start()
    return api, (tmp_path / "api.token").read_text().strip()


def test_acq03_http11_keepalive_gzip_deflate_etag_auth_and_client(tmp_path):
    clock = FakeClock()
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    _seed_known_pcu_identities(owner)
    owner.run_cycle()
    api, token = _start_api(tmp_path, owner)
    port = api.port
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        # First request: compressed gzip, explicit Content-Length, HTTP/1.1.
        conn.request("GET", "/v1/snapshot", headers={
            "Authorization": f"Bearer {token}",
            "Accept-Encoding": "gzip",
        })
        response = conn.getresponse()
        raw_body = response.read()
        assert response.status == 200
        assert response.version == 11
        assert response.getheader("Content-Encoding") == "gzip"
        assert int(response.getheader("Content-Length")) == len(raw_body)
        etag = response.getheader("ETag")
        assert etag
        snapshot = json.loads(gzip.decompress(raw_body))
        assert snapshot["sequence"] == 1
        assert snapshot["blocks"]["ac"]["outcome"] == "success"
        assert api._server.total_connection_count == 1

        # Second request over the same TCP connection: ETag 304 no body.
        conn.request("GET", "/v1/snapshot", headers={
            "Authorization": f"Bearer {token}",
            "If-None-Match": etag,
        })
        response = conn.getresponse()
        assert response.status == 304
        assert response.read() == b""
        assert response.getheader("ETag") == etag
        assert api._server.not_modified_response_count >= 1
        assert api._server.total_connection_count == 1

        # Backward-compatible uncompressed JSON when no Accept-Encoding.
        conn.request("GET", "/v1/snapshot", headers={
            "Authorization": f"Bearer {token}",
        })
        response = conn.getresponse()
        raw_plain = response.read()
        assert response.status == 200
        assert response.getheader("Content-Encoding") is None
        assert json.loads(raw_plain)["sequence"] == 1

        # Deflate negotiation round-trip on the same connection.
        conn.request("GET", "/v1/snapshot", headers={
            "Authorization": f"Bearer {token}",
            "Accept-Encoding": "deflate",
        })
        response = conn.getresponse()
        raw_deflate = response.read()
        assert response.status == 200
        assert response.getheader("Content-Encoding") == "deflate"
        assert json.loads(zlib.decompress(raw_deflate))["sequence"] == 1
        assert api._server.total_connection_count == 1

        # Authentication remains enforced (with and without compression).
        conn.request("GET", "/v1/snapshot", headers={
            "Accept-Encoding": "gzip",
        })
        response = conn.getresponse()
        unauth_body = response.read()
        assert response.status == 401
        if response.getheader("Content-Encoding") == "gzip":
            unauth_body = gzip.decompress(unauth_body)
        assert json.loads(unauth_body)["error"] == "authentication_required"
        conn.close()

        # SnapshotClient reuses persistent connection(s), decodes gzip and
        # uses ETag/If-None-Match cached 304 behavior transparently.
        client = SnapshotClient("127.0.0.1", port=port, token=token)
        try:
            connections_before = api._server.total_connection_count
            encoded_before = api._server.content_encoded_response_count
            not_modified_before = api._server.not_modified_response_count
            first = client.fetch_snapshot()
            assert first["sequence"] == 1
            # Mutating the caller's returned object must not corrupt cache.
            first["blocks"]["ac"]["raw_words"].append(1234)
            second = client.fetch_snapshot()
            assert second["sequence"] == 1
            assert len(second["blocks"]["ac"]["raw_words"]) == 62
            third = client.fetch_snapshot()
            assert third["sequence"] == 1
            assert api._server.total_connection_count == connections_before + 1
            assert api._server.content_encoded_response_count > encoded_before
            assert api._server.not_modified_response_count > \
                not_modified_before
            # Repeated requests reused the single pooled connection.
            assert api._server.total_connection_count == connections_before + 1
        finally:
            client.close()

        bad_client = SnapshotClient("127.0.0.1", port=port, token="wrong")
        try:
            with pytest.raises(SnapshotClientError) as excinfo:
                bad_client.fetch_snapshot()
            assert excinfo.value.category == "snapshot_auth_error"
        finally:
            bad_client.close()
    finally:
        api.stop()
        owner.close()


def test_acq03_bounded_workers_slow_client_timeout_and_overload(tmp_path):
    clock = FakeClock()
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    owner.run_cycle()
    api, token = _start_api(
        tmp_path, owner, max_workers=2, request_timeout_s=0.25)
    port = api.port
    sockets = []
    try:
        # Two slow clients hold both bounded worker slots with partial headers.
        for _ in range(2):
            sock = socket.create_connection(("127.0.0.1", port), timeout=2.0)
            sock.sendall(
                b"GET /v1/snapshot HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Authorization: Bearer " + token.encode() + b"\r\n")
            sockets.append(sock)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and \
                api._server.active_worker_count < 2:
            time.sleep(0.01)
        assert api._server.active_worker_count == 2

        # Overload gets an explicit JSON 503 quickly and never spawns more
        # workers than the configured bound.
        third = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
        started = time.monotonic()
        third.request("GET", "/v1/snapshot", headers={
            "Authorization": f"Bearer {token}"})
        response = third.getresponse()
        body = json.loads(response.read())
        elapsed = time.monotonic() - started
        third.close()
        assert response.status == 503
        assert body["error"] == "server_overloaded"
        assert body["error_category"] == "server_overloaded"
        assert elapsed < 0.5
        assert api._server.active_worker_count == 2
        assert api._server.overload_rejection_count == 1

        # Per-socket timeout closes the slow clients and releases workers.
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and \
                api._server.active_worker_count > 0:
            time.sleep(0.01)
        assert api._server.active_worker_count == 0
        for sock in sockets:
            sock.settimeout(0.5)
            try:
                assert sock.recv(64) == b""
            except OSError:
                pass
            sock.close()
        sockets = []

        # Normal request succeeds again; auth still enforced.
        normal = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
        normal.request("GET", "/v1/health", headers={
            "Authorization": f"Bearer {token}"})
        response = normal.getresponse()
        assert response.status == 200
        assert json.loads(response.read())["read_only"] is True
        normal.request("GET", "/v1/snapshot")
        response = normal.getresponse()
        assert response.status == 401
        assert json.loads(response.read())["error"] == "authentication_required"
        normal.close()
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
        api.stop()
        owner.close()


def test_acq03_client_reconnects_after_idle_connection_closed(tmp_path):
    clock = FakeClock()
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    owner.run_cycle()
    api, token = _start_api(tmp_path, owner, max_workers=2,
                            request_timeout_s=0.3)
    client = SnapshotClient(
        "127.0.0.1", port=api.port, token=token, max_connections=2,
        network_timeout_s=2.0)
    try:
        first = client.fetch_snapshot()
        assert first["sequence"] == 1
        connections_after_first = api._server.total_connection_count
        # Exceed the server's idle keep-alive timeout so the server closes the
        # persistent socket; the next GET must transparently reconnect once.
        time.sleep(0.45)
        second = client.fetch_snapshot()
        assert second["sequence"] == 1
        assert api._server.total_connection_count == \
            connections_after_first + 1
    finally:
        client.close()
        api.stop()
        owner.close()


# ---------------------------------------------------------------------------
# ACQ-04 commissioning single cycle driver
# ---------------------------------------------------------------------------

def test_acq04_run_forever_and_commissioning_endpoint_single_cadence(
        tmp_path, monkeypatch):
    from test_pcu_commissioning import (
        CommissioningFakeGatewayClient, CommissioningFakeTransport,
        FakeControllerHandover, _write_authorization,
    )
    import ari_sofar.local_acquisition.api as api_module

    transport = CommissioningFakeTransport()
    base_config = load_local_acquisition_config(
        _write_local_config(tmp_path, pcu_interval_s=30.0))
    # Endpoint/commissioning stays disabled by default configuration.
    assert base_config.pcu_commissioning.enabled is False
    config = replace(
        base_config, poll_interval_s=0.1, cycle_budget_s=0.9,
        max_control_blocks_per_cycle=20)
    owner = LocalAcquisitionOwner(config, transport=transport)
    auth_path = _write_authorization(tmp_path)
    fake_client = CommissioningFakeGatewayClient(transport)
    controller = FakeControllerHandover(fake_client)
    monkeypatch.setattr(api_module, "PcuSelectorCommandClient",
                        lambda **kwargs: fake_client)
    monkeypatch.setattr(api_module, "EmsControllerHandoverClient",
                        lambda **kwargs: controller)
    commission_token = tmp_path / "local_commissioning.token"
    commission_token.write_text("local-commission-token")
    commission_token.chmod(0o600)
    pcu_config = LocalPcuCommissioningConfig(
        enabled=True,
        authorization_file=str(auth_path),
        journal_file=str(tmp_path / "journal.json"),
        token_file=str(commission_token),
        controller_address="127.0.0.1", controller_port=18090,
        controller_config_token_file=str(tmp_path / "controller.token"),
        controller_status_token_file=str(tmp_path / "controller-status.token"))
    api = LocalAcquisitionApi(
        replace(owner.config.api, port=0), owner,
        pcu_commissioning_config=pcu_config).start()
    stop_event = threading.Event()
    owner_thread = threading.Thread(
        target=owner.run_forever, kwargs={"stop_event": stop_event},
        daemon=True)
    owner_thread.start()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and owner.sequence < 2:
            time.sleep(0.02)
        state = {"active": 0, "overlaps": 0}
        cycle_starts: list[float] = []
        counter_lock = threading.Lock()
        original_run_cycle = owner.run_cycle

        def observed_run_cycle():
            with counter_lock:
                if state["active"]:
                    state["overlaps"] += 1
                state["active"] += 1
                cycle_starts.append(time.monotonic())
            try:
                return original_run_cycle()
            finally:
                with counter_lock:
                    state["active"] -= 1

        owner.run_cycle = observed_run_cycle

        # Dedicated token gate remains enforced.
        wrong = urllib.request.Request(
            f"http://127.0.0.1:{api.port}/v1/pcu-commissioning/run",
            method="POST", data=b"{}",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer "
                     + (tmp_path / "api.token").read_text().strip()})
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(wrong, timeout=4)
        assert excinfo.value.code == 401

        request = urllib.request.Request(
            f"http://127.0.0.1:{api.port}/v1/pcu-commissioning/run",
            method="POST", data=b"{}",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer local-commission-token"})
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read())
            assert response.status == 200
        elapsed = time.monotonic() - started
        assert result["request_status"] == "success"
        assert result["ok"] is True
        assert result["restoration_verified"] is True
        assert result["restoration_required"] is False
        assert transport.selector == 1
        assert fake_client.writes == [(2, "ok"), (1, "ok")]
        assert controller.calls == ["manual_control", "resume_autonomous"]
        assert result["commissioning"]["selector_restoration_journal"][
            "record"]["status"] == "completed"
        # Single cycle driver: no overlapping cycles and scheduled cadence.
        assert state["overlaps"] == 0
        gaps = [later - earlier
                for earlier, later in zip(cycle_starts, cycle_starts[1:])]
        assert gaps
        assert min(gaps) >= 0.07, gaps
        # Commissioning did not add a second driver/back-to-back cycles.
        assert len(cycle_starts) <= int(elapsed / 0.1) + 3
        # Consolidated result published through owner snapshot (no extra I/O).
        published = owner.snapshot()
        assert published["pcu_investigation"]["ok"] is True
        assert published["pcu_investigation"]["commissioning"][
            "controller_handover"]["performed"] is True
    finally:
        stop_event.set()
        owner_thread.join(3.0)
        api.stop()
        owner.close()


# ---------------------------------------------------------------------------
# NET-01 snapshot payload/compression
# ---------------------------------------------------------------------------

def test_net01_payload_dedupe_provenance_roundtrip_and_size_budget(tmp_path):
    from ari_sofar.web.snapshot_views import snapshot_to_latest

    clock = FakeClock()
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    _seed_known_pcu_identities(owner)
    try:
        snapshot = owner.run_cycle()
        # Fresh success blocks do not duplicate raw words/provenance in
        # last_success (each current success already carries them).
        for block in snapshot["blocks"].values():
            assert block["outcome"] == "success"
            assert block["fresh"] is True
            assert block["last_success"] is None
            assert isinstance(block["provenance"], dict)
            for name in ("catalogue_id", "catalogue_version",
                         "config_digest", "gateway_session_id",
                         "write_capability"):
                assert name in block["provenance"]
        # Canonical in-memory provenance sharing for blocks read in one cycle.
        essential = [owner._blocks[name]["latest"]["provenance"]
                     for name in ("ac", "pv", "battery")]
        assert len({id(item) for item in essential}) == 1
        # Published copies remain independent.
        snapshot["blocks"]["ac"]["provenance"]["device_id"] = "mutated"
        again = owner.snapshot()
        assert again["blocks"]["ac"]["provenance"]["device_id"] == \
            "inverter_home"
        assert again["blocks"]["pv"]["provenance"]["device_id"] == \
            "inverter_home"

        # Payload budget: meaningful uncompressed reduction + gzip <= 6 KB.
        raw = json.dumps(snapshot, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(raw, 6)
        assert len(gz) <= 6000, len(gz)
        assert len(raw) < 45000, len(raw)
        assert len(raw) < 61274  # audit baseline post-disable snapshot

        # Phase 8.2B Viewer provenance validation still round-trips.
        token = tmp_path / "api.token"
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082, token_file=str(token),
            use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        latest = snapshot_to_latest(snapshot, device, catalogue)
        assert latest["measurements"]
        block_item = {b["name"]: b for b in latest["blocks"]}["battery"]
        assert block_item["provenance"] == \
            snapshot["blocks"]["battery"]["provenance"]
        by_name = {m["name"]: m for m in latest["measurements"]}
        assert by_name["battery1_power"]["value"] == 100.0
        assert by_name["battery1_power"]["provenance"] == \
            snapshot["blocks"]["battery"]["provenance"]
        assert latest["provenance"]["catalogue_id"] == snapshot["catalogue_id"]
        assert latest["provenance"]["gateway_channel"] == \
            snapshot["gateway"]["channel"]

        # Failed/stale blocks preserve last_success raw evidence, labelled
        # stale/historical; current block never substitutes it as fresh.
        transport = owner.transport
        transport.fail = True
        clock.advance(16.0)
        failed = owner.run_cycle()
        battery = failed["blocks"]["battery"]
        assert battery["outcome"] != "success"
        assert battery["fresh"] is False
        assert battery["raw_words"] is None
        assert battery["last_success"]["raw_words"] == \
            snapshot["blocks"]["battery"]["raw_words"]
        assert battery["last_success"]["stale"] is True
        assert battery["last_success"]["fresh"] is False
        failed_latest = snapshot_to_latest(failed, device, catalogue)
        failed_item = {
            b["name"]: b for b in failed_latest["blocks"]}["battery"]
        assert failed_item["decode_outcome"] == "not_run"
        assert failed_item["last_success"]["raw_words"] == \
            snapshot["blocks"]["battery"]["raw_words"]
        assert failed_item["last_success"]["stale"] is True
    finally:
        owner.close()


def test_net01_gzip_budget_with_pcu_data_preserved(tmp_path):
    from ari_sofar.local_acquisition.pcu_investigation import (
        PcuInvestigationTransaction,
    )
    from test_pcu_telemetry import PcuFakeTransport

    clock = FakeClock()
    transport = PcuFakeTransport()
    config = load_local_acquisition_config(
        _write_local_config(tmp_path, pcu_interval_s=30.0))
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        owner.run_cycle()
        tx = PcuInvestigationTransaction(transport=transport, offline=True)
        result = owner.run_pcu_investigation(tx, max_cycles=40)
        assert result["ok"] is True
        snapshot = owner.snapshot()
        assert snapshot["pcu_investigation_last_verified"] is not None
        assert snapshot["pcu_investigation_last_verified"]["modules"]
        raw = json.dumps(snapshot, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(raw, 6)
        assert len(gz) <= 6000, (len(gz), len(raw))
        assert len(raw) < 60000, len(raw)
    finally:
        owner.close()


# ---------------------------------------------------------------------------
# RES-03 ownership lease/fsync bounds
# ---------------------------------------------------------------------------

def test_res03_ownership_lease_renewed_near_ttl_and_bounded_per_cycle(
        tmp_path):
    clock = FakeClock()
    owner, _ = _owner(tmp_path, FakeReadTransport(), clock)
    try:
        write_calls = [0]
        lock_calls = [0]
        original_write = owner.ownership._write_locked
        original_with_lock = owner.ownership._with_lock

        def counted_write(data):
            write_calls[0] += 1
            return original_write(data)

        def counted_with_lock(callback):
            lock_calls[0] += 1
            return original_with_lock(callback)

        owner.ownership._write_locked = counted_write
        owner.ownership._with_lock = counted_with_lock

        # First cycle acquires/writes the local lease once.
        owner.run_cycle()
        assert write_calls[0] == 1
        assert lock_calls[0] <= 2  # one ownership validation per cycle

        # Many cycles well within TTL do not rewrite/fsync the lease or re-open
        # the ownership lock for every block.
        write_calls[0] = 0
        lock_calls[0] = 0
        for _ in range(10):
            clock.advance(1.0)
            snapshot = owner.run_cycle()
            assert snapshot["blocks"]["ac"]["fresh"] is True
        assert write_calls[0] == 0
        assert lock_calls[0] <= 2 * 10

        # Near the TTL margin (30s TTL, renew margin 15s) renewal writes once.
        clock.advance(5.0)  # total t=15s
        owner.run_cycle()
        assert write_calls[0] == 1
    finally:
        owner.close()


def test_res03_slow_ownership_lock_does_not_stale_essential_or_overrun(
        tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, max_control_blocks_per_cycle=3,
        passive_fault_bms_interval_s=5.0, poll_interval_s=1.0,
        cycle_budget_s=0.9)
    try:
        lock_calls = [0]
        original_with_lock = owner.ownership._with_lock

        def slow_lock(callback):
            lock_calls[0] += 1
            # Simulate a 250 ms ownership lock delay inside the cycle.
            clock.advance(0.25)
            return original_with_lock(callback)

        owner.ownership._with_lock = slow_lock
        transport.on_read = lambda address, quantity: clock.advance(0.05)
        protection_names = (
            "bms_realtime", "bms_alarms", "fault_words_1_18",
            "fault_words_19_30")
        for cycle in range(8):
            lock_calls[0] = 0
            started = clock.monotonic()
            snapshot = owner.run_cycle()
            elapsed = clock.monotonic() - started
            # Old per-block ownership checks would accumulate ~17 * 0.25s.
            assert lock_calls[0] <= 2, (cycle, lock_calls[0])
            assert elapsed <= 1.0, (cycle, elapsed)
            assert snapshot["overrun"] is False
            assert snapshot["scheduling"]["last_cycle_duration_s"] <= 1.0
            for spec in ("ac", "pv", "battery", "load_mask"):
                block = snapshot["blocks"][spec]
                assert block["outcome"] == "success"
                assert block["fresh"] is True
            for name in protection_names:
                block = snapshot["blocks"][name]
                assert block["outcome"] in ("success", "not_acquired")
                if block["outcome"] == "success":
                    assert block["fresh"] is True
            clock.advance(max(0.0, owner.config.poll_interval_s - elapsed))
        # All protection blocks were sampled and remained fresh under the
        # bounded ownership checks.
        final = owner.snapshot()
        for name in protection_names:
            assert final["blocks"][name]["outcome"] == "success"
            assert final["blocks"][name]["fresh"] is True
    finally:
        owner.close()


def test_acq04_interrupt_waits_for_inflight_cycle_lock(tmp_path):
    clock = FakeClock()
    owner, _ = _owner(tmp_path, clock=clock)
    try:
        clock.advance(1.0)
        owner.run_cycle()

        class _Transaction:
            done = False
            result = None

            def __init__(self):
                self.interrupt_calls = []

            def interrupt(self, reason, can_restore=True):
                self.interrupt_calls.append((reason, can_restore))
                self.done = True

        transaction = _Transaction()
        owner._pcu_investigation = transaction
        holder_ready = threading.Event()
        release = threading.Event()
        interrupt_done = threading.Event()
        observed = {}

        def hold_cycle_lock():
            with owner._lock:
                holder_ready.set()
                release.wait(timeout=2.0)

        def interrupt_from_timeout():
            owner._interrupt_pcu_investigation(
                transaction, "max_cycles_exhausted")
            observed["owner_tx"] = owner._pcu_investigation
            interrupt_done.set()

        holder = threading.Thread(target=hold_cycle_lock)
        holder.start()
        assert holder_ready.wait(2.0)
        waiter = threading.Thread(target=interrupt_from_timeout)
        waiter.start()
        # While the in-flight cycle lock is held, timeout/fallback must not
        # interrupt the transaction or drop restoration accounting.
        assert not interrupt_done.wait(0.05)
        assert transaction.interrupt_calls == []
        release.set()
        holder.join(timeout=2.0)
        waiter.join(timeout=2.0)
        assert interrupt_done.is_set()
        assert transaction.interrupt_calls == [
            ("max_cycles_exhausted", False)]
        assert observed["owner_tx"] is None
    finally:
        owner.close()


def test_res03_ownership_cache_observes_external_lease_change_and_expiry(
        tmp_path):
    clock = FakeClock()
    owner, _ = _owner(tmp_path, clock=clock)
    try:
        clock.advance(1.0)
        owner.run_cycle()
        assert owner.snapshot()["paused_for_ownership"] is False
        # Another process (same durable lease contract) preempts local
        # acquisition; snapshot/cycle must observe it without waiting for a
        # local mutation generation.
        owner.ownership.acquire(
            MANUAL_CONTROL, "external-operator", ttl_s=30.0,
            reason="synthetic external handover")
        immediate = owner.snapshot()
        assert immediate["paused_for_ownership"] is True
        assert immediate["ownership"]["lease"]["mode"] == MANUAL_CONTROL
        assert owner._cycle_allows_local_acquisition() is False
        clock.advance(1.0)
        paused = owner.run_cycle()
        assert paused["paused_for_ownership"] is True
        assert paused["communication_outcome"] == "paused_for_ownership"
        # Lease expiry is also observed via the cached expiry timestamp.
        clock.advance(31.0)
        assert owner._cycle_allows_local_acquisition() is True
        assert owner.snapshot()["paused_for_ownership"] is False
        resumed = owner.run_cycle()
        assert resumed["paused_for_ownership"] is False
    finally:
        owner.close()


def test_res03_slow_renewal_fsync_overrun_reports_and_stays_fresh(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, max_control_blocks_per_cycle=0,
        poll_interval_s=1.0, cycle_budget_s=0.9)
    try:
        original_write = owner.ownership._write_locked

        def slow_fsync_write(data):
            # Simulate 500 ms storage fsync delay on lease creation/renewal.
            clock.advance(0.5)
            return original_write(data)

        owner.ownership._write_locked = slow_fsync_write
        transport.on_read = lambda address, quantity: clock.advance(0.08)
        first_started = clock.monotonic()
        first = owner.run_cycle()
        first_elapsed = clock.monotonic() - first_started
        # Essential reads (8 * 0.08 = 0.64s) + lease fsync (0.5s) exceeds poll
        # interval; overrun is explicit and no stale essential read exists.
        assert first_elapsed >= 1.0
        assert first["overrun"] is True
        for name in ("ac", "pv", "battery", "load_mask"):
            assert first["blocks"][name]["outcome"] == "success"
            assert first["blocks"][name]["fresh"] is True
        # Next cycle within TTL does not rewrite/fsync the lease and returns to
        # budget; essential data remains fresh (no stale overrun cascade).
        clock.advance(1.0)
        second_started = clock.monotonic()
        second = owner.run_cycle()
        second_elapsed = clock.monotonic() - second_started
        assert second_elapsed < 0.9
        assert second["overrun"] is False
        for name in ("ac", "pv", "battery", "load_mask"):
            assert second["blocks"][name]["outcome"] == "success"
            assert second["blocks"][name]["fresh"] is True
    finally:
        owner.close()
