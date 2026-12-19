"""Focused synthetic coverage for accurate read-only storage overview."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control import system_log as storage_module
from ari_sofar.control.system_log import (
    SystemLogStore, _sqlite_storage_entry, storage_overview)
from ari_sofar.web.keys import RUNTIME

from test_interactive_control import _service


def _make_sqlite(path: Path, *, rows: int = 30, payload: bytes = b"x" * 1500,
                 delete_rows: bool = False) -> None:
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA page_size=4096")
        db.execute("PRAGMA auto_vacuum=OFF")
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("CREATE TABLE synthetic(id INTEGER PRIMARY KEY, body BLOB)")
        db.executemany(
            "INSERT INTO synthetic(body) VALUES(?)",
            [(payload,) for _ in range(rows)])
        db.commit()
        if delete_rows:
            db.execute("DELETE FROM synthetic")
            db.commit()
    finally:
        db.close()


def _fake_runtime(tmp_path: Path, *, ems_path: Path | None,
                  system_log_path: Path | None = None):
    measurement = tmp_path / "measurement.sqlite"
    control = tmp_path / "ari-sofar-control-audit.sqlite"
    if system_log_path is None:
        system_log_path = tmp_path / "system-log.sqlite"
    runtime = SimpleNamespace(
        queries=SimpleNamespace(path=str(measurement)),
        system_log=SimpleNamespace(
            path=str(system_log_path),
            health=lambda: {"storage_error": None}),
        settings=SimpleNamespace(retention_hours=6,
                                 system_log_max_size_mb=50),
        retention=SimpleNamespace(hours=6),
        ems_config=SimpleNamespace(
            enabled=True, mode="shadow", effective_mode="shadow",
            database=str(ems_path) if ems_path is not None else None,
            retention_hours=24),
        ems_runner=None,
    )
    return runtime, measurement, control, system_log_path


def test_storage_overview_four_databases_page_wal_shm_accounting_and_read_only(
        tmp_path):
    runtime, measurement, control, system_log_path = _fake_runtime(
        tmp_path, ems_path=tmp_path / "ems.sqlite")
    ems = tmp_path / "ems.sqlite"
    _make_sqlite(measurement, rows=40, payload=b"x" * 2000,
                 delete_rows=True)
    _make_sqlite(control, rows=5, payload=b"c" * 300)
    # Keep a WAL writer open so -wal/-shm exist while measuring.
    ems_writer = sqlite3.connect(ems)
    try:
        ems_writer.execute("PRAGMA page_size=4096")
        ems_writer.execute("PRAGMA journal_mode=WAL")
        ems_writer.execute("PRAGMA wal_autocheckpoint=0")
        ems_writer.execute("CREATE TABLE synthetic(id INTEGER PRIMARY KEY, body BLOB)")
        ems_writer.executemany("INSERT INTO synthetic(body) VALUES(?)",
                               [(b"e" * 2000,) for _ in range(20)])
        ems_writer.commit()
        # System log DB with actual schema; keep its WAL connection open while
        # inspecting so its SHM sidecar exists (closed WAL DBs deliberately
        # report occupancy unavailable until its sidecar exists again).
        log_store = SystemLogStore(system_log_path)
        before_files = {path.name for path in tmp_path.iterdir()
                        if path.is_file()}
        before_control = control.read_bytes()
        before_measurement = measurement.read_bytes()
        overview = storage_overview(
            runtime, now_monotonic=1000.0,
            now_utc=datetime(2026, 1, 1, tzinfo=timezone.utc))
        after_files = {path.name for path in tmp_path.iterdir()
                       if path.is_file()}
        assert after_files == before_files
        assert control.read_bytes() == before_control
        assert measurement.read_bytes() == before_measurement

        assert overview["contract"] == "storage_overview_v1"
        assert overview["read_only"] is True
        assert overview["totals"]["monitored_database_count"] == 4
        keys = ("measurement_database", "ems_research_database",
                "control_audit_database", "system_log_database")
        for key in keys:
            assert key in overview
        assert overview["ems_research_database"]["exists"] is True
        assert overview["ems_research_database"]["role"] == "ems_research"
        assert overview["ems_research_database"]["automatic_pruning"] is True
        assert overview["ems_research_database"]["retention_hours"] == 24
        assert overview["control_audit_database"]["immutable_not_auto_pruned"] is True
        assert overview["control_audit_database"]["automatic_pruning"] is False
        assert overview["system_log_database"]["automatic_pruning"] is True
        assert overview["measurement_database"]["automatic_pruning"] is True

        for key in keys:
            entry = overview[key]
            path = {
                "measurement_database": measurement,
                "ems_research_database": ems,
                "control_audit_database": control,
                "system_log_database": system_log_path,
            }[key]
            assert entry["main_bytes"] == path.stat().st_size
            assert entry["allocated_main_bytes"] == entry["main_bytes"]
            assert entry["wal_bytes"] == (
                Path(str(path) + "-wal").stat().st_size
                if Path(str(path) + "-wal").is_file() else 0)
            assert entry["shm_bytes"] == (
                Path(str(path) + "-shm").stat().st_size
                if Path(str(path) + "-shm").is_file() else 0)
            assert entry["total_bytes"] == (
                entry["main_bytes"] + entry["wal_bytes"] + entry["shm_bytes"])
            assert entry["filesystem_footprint_bytes"] == entry["total_bytes"]
            assert entry["page_size"] == 4096
            assert entry["allocated_pages_bytes"] == (
                entry["page_count"] * entry["page_size"])
            assert entry["reusable_bytes"] == (
                entry["freelist_count"] * entry["page_size"])
            assert entry["freelist_bytes"] == entry["reusable_bytes"]
            assert entry["estimated_occupied_bytes"] == (
                entry["allocated_pages_bytes"] - entry["reusable_bytes"])
            assert entry["occupancy_status"] == "estimated"

        measurement_entry = overview["measurement_database"]
        assert measurement_entry["freelist_count"] > 0
        assert measurement_entry["reusable_bytes"] > 0
        assert measurement_entry["estimated_occupied_bytes"] < \
            measurement_entry["allocated_pages_bytes"]
        assert overview["totals"]["total_bytes"] == sum(
            overview[key]["total_bytes"] for key in keys)
        assert overview["totals"]["estimated_occupied_bytes"] == sum(
            overview[key]["estimated_occupied_bytes"] for key in keys)
        assert overview["totals"]["reusable_bytes"] == sum(
            overview[key]["reusable_bytes"] for key in keys)
        assert overview["wal_shm"]["wal_bytes"] == sum(
            overview[key]["wal_bytes"] for key in keys)
        assert overview["wal_shm"]["shm_bytes"] == sum(
            overview[key]["shm_bytes"] for key in keys)
        assert overview["filesystem"]["monitored_database_footprint_bytes"] == \
            overview["totals"]["total_bytes"]

        # First observation: no misleading growth/steady-state extrapolation.
        assert overview["physical_growth"]["status"] == "collecting"
        assert overview["physical_growth"]["growth_bytes_per_hour"] is None
        assert overview["estimated_growth_per_hour_bytes"] is None
        assert overview["estimated_steady_state_bytes"] is None
        assert overview["estimated_steady_state_status"] == "unavailable"
        assert overview["logical_generation"]["status"] == "unavailable"
        assert overview["logical_generation"]["bytes_per_hour"] is None
        assert overview["logical_generation_per_hour_bytes"] is None
        assert overview["safety"]["growth_observations_persisted"] is False
        assert overview["safety"]["database_files_created"] is False

        # Bounded in-memory growth observation after sufficient elapsed time.
        measurement_writer = sqlite3.connect(measurement)
        try:
            measurement_writer.executemany(
                "INSERT INTO synthetic(body) VALUES(?)",
                [(b"y" * 4000,) for _ in range(120)])
            measurement_writer.commit()
        finally:
            measurement_writer.close()
        later = storage_overview(
            runtime, now_monotonic=1000.0 + 601.0,
            now_utc=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(
                seconds=601))
        assert later["physical_growth"]["status"] == "estimated"
        growth = later["measurement_database"]["physical_growth"]
        assert growth["status"] == "estimated"
        expected_main_growth = (
            (later["measurement_database"]["main_bytes"] -
             overview["measurement_database"]["main_bytes"]) / (601.0 / 3600.0))
        assert growth["growth_bytes_per_hour"] == round(expected_main_growth, 3)
        assert later["estimated_growth_per_hour_bytes"] is not None
        assert later["estimated_steady_state_bytes"] is None
        assert later["logical_generation"]["status"] == "unavailable"
    finally:
        try:
            log_store.close()
        except NameError:
            pass
        ems_writer.close()


def test_storage_overview_no_startup_growth_and_no_database_creation(tmp_path):
    runtime, measurement, control, system_log_path = _fake_runtime(
        tmp_path, ems_path=tmp_path / "missing-ems.sqlite")
    _make_sqlite(measurement, rows=300, payload=b"s" * 3000)
    before = {path.name for path in tmp_path.iterdir() if path.is_file()}
    overview = storage_overview(
        runtime, now_monotonic=10.0,
        now_utc=datetime(2026, 1, 1, tzinfo=timezone.utc))
    after = {path.name for path in tmp_path.iterdir() if path.is_file()}
    assert after == before
    assert not (tmp_path / "missing-ems.sqlite").exists()
    assert not control.exists()
    assert not system_log_path.exists()
    assert overview["measurement_database"]["exists"] is True
    assert overview["ems_research_database"]["exists"] is False
    assert overview["control_audit_database"]["exists"] is False
    assert overview["system_log_database"]["exists"] is False
    # Large pre-existing allocation must not be divided by retention hours.
    assert overview["estimated_growth_per_hour_bytes"] is None
    assert overview["physical_growth"]["status"] == "collecting"
    assert overview["estimated_steady_state_bytes"] is None
    assert overview["totals"]["total_bytes"] == \
        overview["measurement_database"]["total_bytes"]


def test_storage_overview_wal_without_shm_reports_unavailable_without_side_effects(
        tmp_path):
    runtime, measurement, _control, _system_log_path = _fake_runtime(
        tmp_path, ems_path=None)
    db = sqlite3.connect(measurement)
    try:
        db.execute("PRAGMA page_size=4096")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE synthetic(id INTEGER PRIMARY KEY, body TEXT)")
        db.execute("INSERT INTO synthetic(body) VALUES('x')")
        db.commit()
    finally:
        db.close()
    for suffix in ("-wal", "-shm"):
        candidate = Path(str(measurement) + suffix)
        if candidate.exists():
            candidate.unlink()
    before = {item.name for item in tmp_path.iterdir() if item.is_file()}
    entry = _sqlite_storage_entry(measurement)
    overview = storage_overview(
        runtime, now_monotonic=100.0,
        now_utc=datetime(2026, 1, 1, tzinfo=timezone.utc))
    after = {item.name for item in tmp_path.iterdir() if item.is_file()}
    assert after == before
    assert not Path(str(measurement) + "-wal").exists()
    assert not Path(str(measurement) + "-shm").exists()
    # Filesystem sizes are still reported normally.
    assert entry["exists"] is True
    assert entry["main_bytes"] == measurement.stat().st_size
    assert entry["wal_bytes"] == 0
    assert entry["shm_bytes"] == 0
    assert entry["total_bytes"] == entry["main_bytes"]
    # Occupancy is temporarily unavailable instead of using immutable mode or
    # creating a sidecar.
    assert entry["occupancy_status"] == "unavailable"
    assert entry["occupancy_reason"] == (
        "wal_database_shm_sidecar_absent_read_only_inspection_unavailable")
    assert entry["page_size"] is None
    assert entry["page_count"] is None
    assert entry["freelist_count"] is None
    assert entry["reusable_bytes"] is None
    assert entry["estimated_occupied_bytes"] is None
    overview_entry = overview["measurement_database"]
    assert overview_entry["exists"] is True
    assert overview_entry["main_bytes"] == measurement.stat().st_size
    assert overview_entry["total_bytes"] == overview_entry["main_bytes"]
    assert overview_entry["occupancy_status"] == "unavailable"
    assert overview_entry["estimated_occupied_bytes"] is None
    assert overview["totals"]["estimated_occupied_bytes"] is None
    assert overview["physical_growth"]["status"] == "collecting"


def test_storage_overview_api_includes_ems_and_is_read_only(tmp_path):
    app, _home, _lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    ems_path = Path(runtime.ems_config.database)
    _make_sqlite(ems_path, rows=12, payload=b"e" * 1000)
    control_path = tmp_path / "ari-sofar-control-audit.sqlite"
    system_path = Path(runtime.system_log.path)
    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # The test server starts its System Log runtime; capture files
            # after that startup and verify the read-only overview creates
            # nothing further (in particular no control-audit database).
            before_main = {path.name for path in tmp_path.iterdir()
                           if path.is_file() and path.suffix == ".sqlite"}
            response = await client.get("/api/v1/storage/overview")
            assert response.status == 200
            payload = await response.json()
            assert payload["ems_research_database"]["exists"] is True
            assert payload["ems_research_database"]["role"] == "ems_research"
            assert payload["ems_research_database"]["main_bytes"] == \
                ems_path.stat().st_size
            assert payload["ems_research_database"]["automatic_pruning"] is True
            assert payload["ems_research_database"]["retention"]["configured_hours"] == 24
            assert payload["control_audit_database"]["exists"] is False
            assert payload["system_log_database"]["exists"] is True
            assert payload["system_log_database"]["automatic_pruning"] is True
            assert payload["totals"]["total_bytes"] == sum(
                payload[key]["total_bytes"] for key in (
                    "measurement_database", "ems_research_database",
                    "control_audit_database", "system_log_database"))
            alias = await client.get("/api/v1/system-log/storage")
            assert alias.status == 200
            assert (await alias.json())["contract"] == "storage_overview_v1"
            assert (await client.post(
                "/api/v1/storage/overview", json={})).status == 405
            after_main = {path.name for path in tmp_path.iterdir()
                          if path.is_file() and path.suffix == ".sqlite"}
            assert after_main == before_main
        finally:
            await client.close()

    asyncio.run(run())
    assert not control_path.exists()
    assert production.exists()
    assert system_path.exists()
