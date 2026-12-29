"""Focused shared-snapshot live-history export regression tests (offline)."""
from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import CommunicationInterface, Device, Settings
from ari_sofar.evidence_export import (
    DECODED_COLUMNS, SHARED_DECODED_COLUMNS, SHARED_RAW_COLUMNS,
    export_lines,
)
from ari_sofar.local_acquisition.client import SnapshotClientError
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web import routes
from ari_sofar.web.application import create_app

from test_shared_acquisition import ROOT
from test_web import fixture as sqlite_export_fixture


START = "2026-12-29T16:17:00+00:00"
END = "2026-12-29T16:27:00+00:00"


def _shared_settings(tmp_path):
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    token = tmp_path / "snapshot.token"
    token.write_text("synthetic-token")
    token.chmod(0o600)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=str(token),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", poll_interval=1.0,
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=18082, token_file=str(token), use_tls=False,
            network_timeout_s=4.0),))
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)
    return settings, database, catalogue, device


def _summary_sample(stamp, *, name="battery1_power", value=100.0,
                    resolution="minute", source="omarchy_summary",
                    measurement_id=7001):
    return {
        "device_id": "inverter_home", "measurement_id": measurement_id,
        "name": name, "value": value, "unit": "W",
        "recorded_at": stamp, "response_received_at": stamp,
        "request_started_at": None, "source": source,
        "resolution": resolution, "quality": "summary_mean",
        "outcome": "success", "semantic_status": "summary",
        "sign_status": "summary", "catalogue_id": "compact_summaries",
        "catalogue_version": "v2", "decoder_version": "summary/2",
        "block_name": "summary",
    }


def _ring_sample(stamp, *, name="ac_frequency", value=50.0,
                 block_name="ac", sequence=431500, measurement_id=8001,
                 raw_words=(5000,), outcome="success",
                 quality="fresh_success", source="local_acquisition"):
    return {
        "device_id": "inverter_home", "measurement_id": measurement_id,
        "name": name, "value": value, "unit": "Hz",
        "recorded_at": stamp, "response_received_at": stamp,
        "request_started_at": stamp, "sequence": sequence,
        "observed_sequence": sequence, "source": source,
        "block_name": block_name, "raw_words": list(raw_words),
        "quality": quality, "outcome": outcome, "error": None,
        "error_category": None, "semantic_status": "provisional",
        "sign_status": "not_applicable", "catalogue_id": "sofar_hyd_g3_v06",
        "catalogue_version": "0.6.0",
        "decoder_version": "ari-sofar-decoder/0.1.1",
    }


def test_export_lines_shared_decoded_merges_summary_and_ring_provenance(
        tmp_path):
    database = tmp_path / "viewer.sqlite"
    store = Store(database)
    try:
        summary = _summary_sample("2026-12-29T16:18:00+00:00",
                                  measurement_id=7001)
        ring = _ring_sample("2026-12-29T16:26:30+00:00",
                            measurement_id=8001)
        outside = _ring_sample("2026-12-29T16:30:00+00:00",
                               measurement_id=8002)
        lines = list(export_lines(
            store.db, "inverter_home", "decoded", "csv", START, END,
            shared_history={"summaries": [summary],
                            "ram_ring": [ring, outside]}))
    finally:
        store.close()
    rows = list(csv.DictReader(io.StringIO("".join(lines))))
    assert tuple(lines[0].strip().split(",")) == SHARED_DECODED_COLUMNS
    assert set(DECODED_COLUMNS) <= set(rows[0])
    assert len(rows) == 2
    assert [row["name"] for row in rows] == ["battery1_power", "ac_frequency"]
    assert rows[0]["source"] == "omarchy_summary"
    assert rows[0]["resolution"] == "minute"
    assert rows[0]["decoder_version"] == "summary/2"
    assert rows[0]["cycle_id"].startswith("summary:minute:")
    assert rows[1]["source"] == "local_acquisition"
    assert rows[1]["resolution"] == "raw_ram"
    assert rows[1]["decoder_version"] == "ari-sofar-decoder/0.1.1"
    assert rows[1]["cycle_id"] == "omarchy:inverter_home:431500"
    assert rows[1]["value"] == "50.0"


def test_export_lines_shared_raw_ring_and_non_overlapped_persisted(
        tmp_path):
    database = tmp_path / "viewer.sqlite"
    store = Store(database)
    old = datetime(2026, 12, 29, 16, 17, 10, tzinfo=timezone.utc)
    overlap = datetime(2026, 12, 29, 16, 20, 0, tzinfo=timezone.utc)
    try:
        for cycle_id, when, raw in (
                ("persisted-old", old, (101, 102)),
                ("persisted-overlap", overlap, (201, 202))):
            store.begin_cycle(cycle_id, "inverter_home", when.isoformat(),
                              "sofar_hyd_g3_v06", "0.6.0", "test")
            block = BlockResult("ac", 0x0480, len(raw), when,
                                when + timedelta(milliseconds=50), 1.0,
                                raw, "success")
            block_id = store.add_block(
                cycle_id, "inverter_home", block, "sofar_hyd_g3_v06",
                "0.6.0", "test")
            store.set_decode_outcome(block_id, "success")
            store.finish_cycle(cycle_id, (when + timedelta(milliseconds=60)).isoformat(),
                               False, "success")
        ring = _ring_sample(
            "2026-12-29T16:20:00+00:00", block_name="ac",
            sequence=431600, measurement_id=8100, raw_words=(301, 302))
        lines = list(export_lines(
            store.db, "inverter_home", "raw", "jsonl", START, END,
            shared_history={"raw_ring": [ring]}))
    finally:
        store.close()
    records = [json.loads(line) for line in lines if line.strip()]
    assert len(records) == 2
    by_source = {record["source"]: record for record in records}
    assert set(by_source) == {"local_acquisition", "viewer_sqlite"}
    ring_record = by_source["local_acquisition"]
    assert ring_record["resolution"] == "raw_ram"
    assert ring_record["block_name"] == "ac"
    assert ring_record["register_address"] == 0x0480
    assert ring_record["raw_words"] == [301, 302]
    persisted_record = by_source["viewer_sqlite"]
    assert persisted_record["resolution"] == "persisted_sqlite"
    assert persisted_record["raw_words"] == [101, 102]
    # Both persisted records existed in the window; the one overlapping the
    # RAM ring timestamp was suppressed in favour of the live ring block.
    assert persisted_record["cycle_id"] == "persisted-old"


def test_export_route_shared_decoded_and_raw_rows_and_empty_and_error(
        tmp_path, monkeypatch):
    settings, database, catalogue, device = _shared_settings(tmp_path)

    async def fake_history(device_, *, start=None, end=None, channels=None,
                           limit=1000, after=None, include_raw=False):
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)
        if include_raw:
            samples = [_ring_sample(
                "2026-12-29T16:20:00+00:00", raw_words=(301, 302))]
            resolution = "raw_ram"
        elif end_dt - start_dt > timedelta(seconds=900):
            samples = [_summary_sample("2026-12-29T16:18:00+00:00")]
            resolution = "minute"
        else:
            samples = [_ring_sample("2026-12-29T16:26:30+00:00")]
            resolution = "raw_ram"
        return {
            "samples": samples, "has_more": False, "next_after": None,
            "resolution": resolution, "history_source": (
                "summaries" if resolution == "minute" else "raw_ram"),
            "retention": {"summary_retention_days": 7,
                          "hour_retention_days": 730,
                          "day_retention_days": 3650},
            "read_only": True, "physical_write_capability": False,
            "device_id": device_.id,
        }

    monkeypatch.setattr(routes, "_fetch_local_history", fake_history)

    async def check():
        app = create_app(settings, {"inverter_home": catalogue}, database,
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            decoded = await client.get("/api/v1/export", params={
                "device": "inverter_home", "layer": "decoded",
                "format": "csv", "start": START, "end": END})
            assert decoded.status == 200
            rows = list(csv.DictReader(io.StringIO(await decoded.text())))
            assert len(rows) == 2
            assert {row["source"] for row in rows} == {
                "omarchy_summary", "local_acquisition"}
            assert {row["resolution"] for row in rows} == {"minute", "raw_ram"}
            assert all(set(DECODED_COLUMNS) <= set(row) for row in rows)

            raw = await client.get("/api/v1/export", params={
                "device": "inverter_home", "layer": "raw",
                "format": "jsonl", "start": START, "end": END})
            assert raw.status == 200
            raw_records = [json.loads(line) for line in
                           (await raw.text()).splitlines() if line.strip()]
            assert raw_records
            assert raw_records[0]["source"] == "local_acquisition"
            assert raw_records[0]["resolution"] == "raw_ram"
            assert raw_records[0]["raw_words"] == [301, 302]
            assert raw_records[0]["register_address"] == 0x0480

            raw_csv = await client.get("/api/v1/export", params={
                "device": "inverter_home", "layer": "raw",
                "format": "csv", "start": START, "end": END})
            assert raw_csv.status == 200
            raw_csv_text = await raw_csv.text()
            assert tuple(raw_csv_text.splitlines()[0].split(",")) == \
                SHARED_RAW_COLUMNS
            raw_csv_rows = list(csv.DictReader(io.StringIO(raw_csv_text)))
            assert {row["source"] for row in raw_csv_rows} == {
                "local_acquisition"}
            assert {row["resolution"] for row in raw_csv_rows} == {"raw_ram"}
            assert [row["original_register_word"] for row in raw_csv_rows] == [
                "301", "302"]

            # Genuinely empty window remains header-only.
            async def empty_history(device_, **kwargs):
                return {"samples": [], "has_more": False,
                        "resolution": kwargs.get("resolution"),
                        "history_source": "summaries", "retention": {},
                        "read_only": True,
                        "physical_write_capability": False,
                        "device_id": device_.id}
            monkeypatch.setattr(routes, "_fetch_local_history", empty_history)
            empty = await client.get("/api/v1/export", params={
                "device": "inverter_home", "layer": "decoded",
                "format": "csv", "start": START, "end": END})
            assert empty.status == 200
            empty_text = await empty.text()
            assert len(empty_text.splitlines()) == 1
            assert tuple(empty_text.strip().split(",")) == SHARED_DECODED_COLUMNS

            async def unavailable(*args, **kwargs):
                raise SnapshotClientError(
                    "snapshot unavailable: synthetic offline",
                    category="snapshot_unavailable")
            monkeypatch.setattr(routes, "_fetch_local_history", unavailable)
            failed = await client.get("/api/v1/export", params={
                "device": "inverter_home", "layer": "decoded",
                "format": "csv", "start": START, "end": END})
            assert failed.status == 503
            message = await failed.text()
            assert "Shared-snapshot history unavailable" in message
            assert "synthetic offline" in message
    asyncio.run(check())


def test_non_shared_snapshot_export_column_contract_unchanged(
        tmp_path, monkeypatch):
    settings, database = sqlite_export_fixture(tmp_path)
    device = settings.devices[0]

    async def should_not_fetch(*args, **kwargs):
        raise AssertionError("non-shared export must not call snapshot history")
    monkeypatch.setattr(routes, "_fetch_local_history", should_not_fetch)
    now = datetime.now(timezone.utc)
    async def check():
        app = create_app(
            settings,
            {d.id: load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
             for d in settings.devices},
            database, start_workers=False)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/v1/export", params={
                "device": device.id, "layer": "decoded", "format": "csv",
                "start": (now - timedelta(minutes=5)).isoformat(),
                "end": (now + timedelta(minutes=5)).isoformat()})
            assert response.status == 200
            header = tuple((await response.text()).splitlines()[0].split(","))
            assert header == DECODED_COLUMNS
            assert "source" not in header
    asyncio.run(check())
