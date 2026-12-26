"""Phase 8.2C NET-03 synthetic tests: event cursors, indexed tail reads,
bounded delta recovery and EMS controller proxy cursor support.

All fixtures are isolated temporary files/loopback fakes; no device, serial
port, production database or real network service is accessed.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from ari_sofar.control.system_log import SystemLogService
from ari_sofar.ems_controller.events import EventLog
from ari_sofar.web import ems_controller as ems_controller_module
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerProxyError, EmsControllerViewConfig,
    register_ems_controller_routes,
)


def _local_payload(rows, *, limit, after_sequence, before_sequence=None,
                   newest_first=False):
    selected = []
    for row in rows:
        sequence = row.get("sequence")
        if after_sequence is not None and sequence <= after_sequence:
            continue
        if before_sequence is not None and sequence >= before_sequence:
            continue
        selected.append(row)
    selected.sort(key=lambda row: row["sequence"])
    if after_sequence is not None and not newest_first:
        selected = selected[:limit]
    else:
        selected = selected[-limit:]
        if newest_first:
            selected.reverse()
    return {
        "contract": "ari_sofar_local_acquisition_snapshot_v1",
        "read_only": True,
        "count": len(selected),
        "events": selected,
        "storage_bytes": 4096,
        "retained_cursor": {
            "after_sequence": after_sequence,
            "before_sequence": before_sequence,
            "newest_first": bool(newest_first),
            "bounded_limit": min(max(1, int(limit)), 1000),
        },
    }


def _local_rows(sequences, *, start=None):
    base = start or datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    return [
        {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "service_version": "test",
            "sequence": sequence,
            "timestamp": (base + timedelta(seconds=sequence)).isoformat(),
            "event": "local_acquisition_observed",
            "severity": "info",
            "hash": f"{sequence:064x}",
            "prev_hash": f"{max(0, sequence - 1):064x}",
            "details": {"index": sequence},
        }
        for sequence in sequences
    ]


def _ems_rows(sequences):
    base = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    return [
        {
            "contract": "ari_sofar_ems_controller_shadow_v1",
            "service_version": "test",
            "sequence": sequence,
            "timestamp": (base + timedelta(seconds=sequence)).isoformat(),
            "event": "controller_status_observed",
            "severity": "info",
            "hash": f"{sequence:064x}",
            "prev_hash": f"{max(0, sequence - 1):064x}",
            "details": {"index": sequence},
        }
        for sequence in sequences
    ]


class _FakeSnapshotClient:
    rows: list[dict] = []
    calls: list[dict] = []
    payload_sizes: list[int] = []
    fail = False

    def __init__(self, *args, **kwargs):
        pass

    def fetch_events(self, *, limit=1000, after_sequence=None,
                     before_sequence=None, newest_first=False):
        type(self).calls.append({
            "limit": limit,
            "after_sequence": after_sequence,
            "before_sequence": before_sequence,
            "newest_first": newest_first,
        })
        if type(self).fail:
            raise ConnectionError("synthetic tunnel unavailable")
        payload = _local_payload(
            type(self).rows, limit=limit, after_sequence=after_sequence,
            before_sequence=before_sequence, newest_first=newest_first)
        type(self).payload_sizes.append(len(json.dumps(
            payload, separators=(",", ":")).encode("utf-8")))
        return payload

    def close(self):
        pass


class _FakeEmsProxy:
    config = SimpleNamespace(enabled=True)
    rows: list[dict] = []
    calls: list[dict] = []
    payload_sizes: list[int] = []

    def events_payload(self, *, limit=50, after_sequence=None,
                       before_sequence=None, newest_first=False):
        type(self).calls.append({
            "limit": limit,
            "after_sequence": after_sequence,
            "before_sequence": before_sequence,
            "newest_first": newest_first,
        })
        payload = _local_payload(
            type(self).rows, limit=limit, after_sequence=after_sequence,
            before_sequence=before_sequence, newest_first=newest_first)
        result = {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "error": None,
            "events": payload["events"],
            "count": payload["count"],
            "storage_bytes": payload["storage_bytes"],
            "retained_cursor": payload["retained_cursor"],
        }
        type(self).payload_sizes.append(len(json.dumps(
            result, separators=(",", ":")).encode("utf-8")))
        return result


@pytest.fixture
def remote_service(tmp_path, monkeypatch):
    _FakeSnapshotClient.rows = []
    _FakeSnapshotClient.calls = []
    _FakeSnapshotClient.payload_sizes = []
    _FakeSnapshotClient.fail = False
    _FakeEmsProxy.rows = []
    _FakeEmsProxy.calls = []
    _FakeEmsProxy.payload_sizes = []
    monkeypatch.setattr(
        "ari_sofar.local_acquisition.client.SnapshotClient",
        _FakeSnapshotClient)
    monkeypatch.setattr(
        "ari_sofar.control.system_log._local_snapshot_interface_for_events",
        lambda _device: SimpleNamespace(
            token_file="/synthetic/token", address="127.0.0.1",
            port=18082, use_tls=False, ca_file=None, network_timeout_s=1.0))
    messages: list[dict] = []
    service = SystemLogService(
        tmp_path / "system-log.sqlite",
        on_message=lambda message: messages.append(dict(message)))
    device = SimpleNamespace(id="inverter_home", name="ARI")
    runtime = SimpleNamespace(
        settings=SimpleNamespace(devices=(device,)),
        system_log_subscribers={object()},
        ems_controller_proxy=_FakeEmsProxy(),
    )
    return service, runtime, messages


def test_system_log_remote_delta_cursors_recovery_gaps_order_and_payload(
        remote_service):
    service, runtime, messages = remote_service
    # Existing history is present before the first steady-state poll; its
    # baseline cursor must not replay all retained history.
    _FakeSnapshotClient.rows = _local_rows(range(1, 6))
    _FakeEmsProxy.rows = _ems_rows([1, 2])

    assert service.poll_remote_events(runtime, force=True) == []
    assert _FakeSnapshotClient.calls == [{
        "limit": 1, "after_sequence": None,
        "before_sequence": None, "newest_first": False}]
    assert _FakeEmsProxy.calls == [{
        "limit": 1, "after_sequence": None,
        "before_sequence": None, "newest_first": False}]

    # 1200 new local events (more than the old 1000-event cap) are recovered
    # across bounded forward pages using the monotonic cursor; order is stable
    # and provenance/hash fields remain attached.
    _FakeSnapshotClient.rows = _local_rows(range(1, 1206))
    _FakeEmsProxy.rows = _ems_rows([1, 2, 3])
    events = service.poll_remote_events(runtime, force=True)
    local_events = [event for event in events
                    if event["event_id"].startswith("omarchy_local_acquisition:")]
    assert len(local_events) == 1200
    assert [event["metadata"]["remote_sequence"] for event in local_events] == \
        list(range(6, 1206))
    assert local_events[0]["event_id"] == (
        "omarchy_local_acquisition:inverter_home:6:"
        + f"{6:064x}"[:16])
    assert local_events[0]["metadata"]["remote_hash"] == f"{6:064x}"
    assert local_events[0]["metadata"]["remote_prev_hash"] == f"{5:064x}"
    assert local_events[0]["evidence_reference"] == (
        f"omarchy_local_acquisition:events:6:" + f"{6:064x}"[:16])
    ems_events = [event for event in events
                  if event["event_id"].startswith("ems_controller:")]
    assert len(ems_events) == 1
    assert ems_events[0]["metadata"]["remote_sequence"] == 3
    # Every delta call carried the monotonic cursor and bounded limit.
    delta_calls = [call for call in _FakeSnapshotClient.calls
                   if call["after_sequence"] is not None]
    assert [call["after_sequence"] for call in delta_calls] == [5, 505, 1005]
    assert all(call["limit"] == 500 for call in delta_calls)
    ems_delta_calls = [call for call in _FakeEmsProxy.calls
                       if call["after_sequence"] is not None]
    assert ems_delta_calls[-1] == {
        "limit": 500, "after_sequence": 2,
        "before_sequence": None, "newest_first": False}

    # Steady-state no-event poll stays tiny (<2 KB), uses the current cursor
    # and publishes no duplicate events.
    service.poll_remote_events(runtime, force=True)
    assert _FakeSnapshotClient.payload_sizes[-1] < 2048
    assert _FakeEmsProxy.payload_sizes[-1] < 2048
    assert _FakeSnapshotClient.calls[-1]["after_sequence"] == 1205
    assert _FakeEmsProxy.calls[-1]["after_sequence"] == 3
    published = [message["event"]["event_id"] for message in messages
                 if message.get("type") == "event"]
    assert len(published) == len(set(published))

    # Retention skip: the next retained row jumps from cursor 1205 to 1211.
    # The skipped range is explicitly reported and projected events remain
    # ordered with their original hash/provenance evidence.
    _FakeSnapshotClient.rows = _local_rows(range(1211, 1221))
    recovered = service.poll_remote_events(runtime, force=True)
    assert [event["metadata"]["remote_sequence"] for event in recovered
            if event["event_id"].startswith("omarchy_local_acquisition:")] == \
        list(range(1211, 1221))
    # A full on-demand query still retrieves retained remote history and
    # surfaces the stream gap discovered during delta polling.
    full_events, statuses = service.remote_events(runtime, force=True)
    assert full_events
    local_status = next(status for status in statuses
                        if status["source"] == "omarchy_local_acquisition")
    assert local_status["stream_cursor_sequence"] == 1220
    assert {"after_sequence": 1205, "before_sequence": 1211,
            "missing_count": 5} in local_status["sequence_gaps"]
    # On-demand behavior remains the full retained query (bounded 1000).
    assert any(call["limit"] == 1000 and call["after_sequence"] is None
               for call in _FakeSnapshotClient.calls)


def test_system_log_remote_projection_failure_preserves_cursor_for_retry(
        remote_service, monkeypatch):
    import ari_sofar.control.system_log as system_log_module
    service, runtime, _messages = remote_service
    _FakeSnapshotClient.rows = _local_rows(range(1, 4))
    _FakeEmsProxy.rows = _ems_rows([1])
    assert service.poll_remote_events(runtime, force=True) == []
    _FakeSnapshotClient.rows = _local_rows(range(1, 7))
    _FakeEmsProxy.rows = _ems_rows([1, 2])

    original = system_log_module._project_local_acquisition_events

    def failing_projector(*args, **kwargs):
        raise RuntimeError("synthetic projection failure")

    monkeypatch.setattr(system_log_module, "_project_local_acquisition_events",
                        failing_projector)
    events = service.poll_remote_events(runtime, force=True)
    assert not [event for event in events
                if event["event_id"].startswith("omarchy_local_acquisition:")]
    # Cursor stayed at baseline 3 because projection failed; restoration must
    # deliver the unprojected rows on the next successful poll.
    monkeypatch.setattr(system_log_module, "_project_local_acquisition_events",
                        original)
    recovered = service.poll_remote_events(runtime, force=True)
    local_sequences = [
        event["metadata"]["remote_sequence"] for event in recovered
        if event["event_id"].startswith("omarchy_local_acquisition:")]
    assert local_sequences == [4, 5, 6]


def test_event_log_tail_cache_cursor_reads_corruption_and_large_log(tmp_path):
    log = EventLog(tmp_path / "events", max_bytes=32_768, max_files=5,
                   fsync=False)
    total = 5000
    for index in range(total):
        log.append("synthetic_event", details={"index": index})
    assert log.sequence == total
    # Tail read after a near-tail cursor must be O(limit) and must not open or
    # parse historical segments at all.
    opened: list[Path] = []
    real_open = Path.open

    def tracking_open(self, *args, **kwargs):
        opened.append(self)
        return real_open(self, *args, **kwargs)

    Path.open = tracking_open
    try:
        started = time.perf_counter()
        for _ in range(100):
            rows = log.read(limit=25, after_sequence=total - 5)
        elapsed = time.perf_counter() - started
    finally:
        Path.open = real_open
    assert [row["sequence"] for row in rows] == list(range(total - 4, total + 1))
    assert opened == []
    assert elapsed < 0.5, elapsed
    # Hash chain fields and raw details remain intact after cache copy.
    import hashlib
    first = rows[0]
    canonical = json.dumps(
        {key: value for key, value in first.items() if key != "hash"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == first["hash"]
    predecessor = log.read(limit=1, after_sequence=total - 6)[0]
    assert first["prev_hash"] == predecessor["hash"]
    assert first["details"] == {"index": total - 5}

    # Older cursors fall back to the retained scan and still page forward from
    # the earliest retained matching rows without skipping.  Rotation may have
    # pruned the original first segments; the gap is simply reflected in the
    # retained sequence start.
    oldest_retained = log.read(limit=1, after_sequence=0)[0]["sequence"]
    assert oldest_retained > 1
    older = log.read(limit=7, after_sequence=0)
    assert [row["sequence"] for row in older] == list(
        range(oldest_retained, oldest_retained + 7))
    # Newest-page semantics remain unchanged for initial/before reads.
    assert [row["sequence"] for row in log.read(limit=3)] == \
        [total - 2, total - 1, total]
    assert [row["sequence"] for row in log.read(limit=3, newest_first=True)] == \
        [total, total - 1, total - 2]
    before = log.read(limit=5, before_sequence=oldest_retained + 4)
    assert [row["sequence"] for row in before] == list(
        range(oldest_retained, oldest_retained + 4))

    # Appended events and corrupt tail lines are handled without fabricating
    # rows or corrupting the hash chain head.
    original_last_hash = log.last_hash
    active = log._segments()[-1]
    with active.open("a", encoding="utf-8") as stream:
        stream.write("not-json\n")
        stream.write('{"sequence": "bad"}\n')
    reloaded = EventLog(tmp_path / "events", max_bytes=32_768, max_files=5,
                        fsync=False)
    assert reloaded.sequence == total
    assert reloaded.last_hash == original_last_hash
    new_record = reloaded.append("after_corrupt_tail")
    assert new_record["sequence"] == total + 1
    assert new_record["prev_hash"] == reloaded.read(
        limit=1, before_sequence=total + 1)[0]["hash"]
    assert [row["sequence"] for row in reloaded.read(
        limit=5, after_sequence=total - 1)] == [total, total + 1]


def test_ems_controller_proxy_events_cursor_contract_and_bounded_payload():
    received: list[dict] = []

    class FakeClient:
        def __init__(self, config):
            self.config = config

        def request(self, method, path, *, token_file, payload=None):
            received.append({"method": method, "path": path,
                             "token_file": token_file, "payload": payload})
            parsed = urlparse(path)
            query = parse_qs(parsed.query)
            limit = int((query.get("limit") or ["50"])[0])
            after = (int(query["after_sequence"][0])
                     if "after_sequence" in query else None)
            before = (int(query["before_sequence"][0])
                      if "before_sequence" in query else None)
            newest_first = (query.get("order") or ["asc"])[0] == "desc"
            rows = _ems_rows([1, 2, 3, 4, 5])
            payload = _local_payload(
                rows, limit=limit, after_sequence=after,
                before_sequence=before, newest_first=newest_first)
            return {
                "contract": "ari_sofar_ems_controller_shadow_v1",
                "shadow_only": True,
                "count": payload["count"],
                "events": payload["events"],
                "storage_bytes": payload["storage_bytes"],
                "retained_cursor": payload["retained_cursor"],
            }

    config = EmsControllerViewConfig(
        enabled=True, address="127.0.0.1", port=18090,
        status_token_file="/synthetic/status-token",
        config_token_file="/synthetic/config-token")
    proxy = EmsControllerProxy(config, client=FakeClient(config))

    delta = proxy.events_payload(limit=2, after_sequence=3)
    assert delta["contract"] == "ems_controller_viewer_v1"
    assert delta["configured"] is True and delta["online"] is True
    assert delta["error"] is None
    assert [row["sequence"] for row in delta["events"]] == [4, 5]
    assert delta["count"] == 2
    assert delta["storage_bytes"] == 4096
    assert delta["retained_cursor"]["after_sequence"] == 3
    assert received[-1]["token_file"] == "/synthetic/status-token"
    query = parse_qs(urlparse(received[-1]["path"]).query)
    assert query["limit"] == ["2"] and query["after_sequence"] == ["3"]

    before = proxy.events_payload(limit=2, before_sequence=4, newest_first=True)
    assert [row["sequence"] for row in before["events"]] == [3, 2]
    query = parse_qs(urlparse(received[-1]["path"]).query)
    assert query["before_sequence"] == ["4"]
    assert query["order"] == ["desc"]

    no_events = proxy.events_payload(limit=5, after_sequence=5)
    assert no_events["events"] == []
    encoded = json.dumps(no_events, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < 2048
    with pytest.raises(EmsControllerProxyError):
        proxy.events_payload(limit=5, after_sequence=-1)


def test_ems_controller_viewer_route_exposes_sequence_cursor_queries():
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from ari_sofar.web.keys import RUNTIME

    calls: list[dict] = []

    class FakeProxy:
        config = SimpleNamespace(enabled=True)

        def events_payload(self, *, limit=50, after_sequence=None,
                           before_sequence=None, newest_first=False):
            calls.append({
                "limit": limit, "after_sequence": after_sequence,
                "before_sequence": before_sequence,
                "newest_first": newest_first,
            })
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True, "online": True, "error": None,
                "events": [], "count": 0, "storage_bytes": 128,
                "retained_cursor": {
                    "after_sequence": after_sequence,
                    "before_sequence": before_sequence,
                    "newest_first": bool(newest_first),
                    "bounded_limit": limit,
                },
            }

    app = web.Application()
    app[RUNTIME] = SimpleNamespace(ems_controller_proxy=FakeProxy())
    register_ems_controller_routes(app)

    async def run():
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                "/api/v1/ems-controller/events",
                params={"limit": "20", "after_sequence": "42"})
            assert response.status == 200
            payload = await response.json()
            assert payload["events"] == []
            assert payload["retained_cursor"]["after_sequence"] == 42
            assert calls[-1] == {
                "limit": 20, "after_sequence": 42,
                "before_sequence": None, "newest_first": False}
            response = await client.get(
                "/api/v1/ems-controller/events",
                params={"before_sequence": "9", "order": "desc"})
            assert response.status == 200
            assert calls[-1]["before_sequence"] == 9
            assert calls[-1]["newest_first"] is True
            invalid = await client.get(
                "/api/v1/ems-controller/events",
                params={"after_sequence": "-1"})
            assert invalid.status == 400
            invalid_order = await client.get(
                "/api/v1/ems-controller/events",
                params={"order": "sideways"})
            assert invalid_order.status == 400

    asyncio.run(run())
