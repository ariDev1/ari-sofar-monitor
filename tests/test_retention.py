"""Rolling retention, persistent device knowledge and safe SQLite reuse."""
import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import (load_settings, parse_retention_hours,
                               update_retention_setting)
from ari_sofar.retention import (RetentionConfirmationRequired, RetentionError,
                                 RetentionManager, read_state, storage_report)
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from test_history_layers_browser import ROOT, HistoryTransport
from ari_sofar.acquisition import acquire_cycle

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def iso(value):
    return value.astimezone(timezone.utc).isoformat()


def add_cycle(store, device, at, cycle_id, *, blocks=("ac",), measurements=5,
              audit=False):
    store.db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
      catalogue_id,catalogue_version,decoder_version,overrun,communication_outcome,
      catalogue_compatibility_status) VALUES(?,?,?,?,?,?,?,?,?,?)""",
      (cycle_id, device, iso(at), iso(at), "cat", "1", "dec", 0, "success",
       "unverified"))
    block_ids = []
    for index, name in enumerate(blocks):
        cursor = store.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,
          start_address,register_count,request_started_at,response_received_at,
          latency_ms,outcome,raw_words_json,decode_outcome,storage_outcome,
          catalogue_id,catalogue_version,decoder_version)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (cycle_id, device, name, index * 10, 10, iso(at), iso(at), 1.0,
           "success", json.dumps([1] * 10), "success", "success", "cat", "1", "dec"))
        block_ids.append(cursor.lastrowid)
    for index in range(measurements):
        cursor = store.db.execute("""INSERT INTO measurements(cycle_id,device_id,name,
          raw_address,raw_words_json,value,unit,decoder_version,semantic_status,
          catalogue_version,block_id,catalogue_id,request_started_at,
          response_received_at,communication_latency_ms,sign_status,validation_status)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (cycle_id, device, f"m{index}", index, json.dumps([index]),
           float(index), "W", "dec", "provisional", "1", block_ids[0], "cat",
           iso(at), iso(at), 1.0, "unvalidated", "provisional"))
        if audit and index == 0:
            store.db.execute("""INSERT INTO provenance_audit VALUES(?,?,?,?,?)""",
                             (cursor.lastrowid, None, block_ids[0], "verified", iso(at)))
    store.db.commit()


def add_aux(store, device, kind, at, snapshot_id, parameter="p1"):
    store.db.execute("""INSERT INTO auxiliary_snapshots(snapshot_id,device_id,kind,
      started_at,completed_at,catalogue_id,catalogue_version,decoder_version,
      compatibility_status,discovery_status) VALUES(?,?,?,?,?,?,?,?,?,?)""",
      (snapshot_id, device, kind, iso(at), iso(at), "cat", "1", "dec",
       "documented_unverified", "completed"))
    cursor = store.db.execute("""INSERT INTO auxiliary_blocks(snapshot_id,parameter_id,
      start_address,register_count,request_started_at,response_received_at,
      latency_ms,outcome,raw_words_json,decode_outcome,storage_outcome)
      VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
      (snapshot_id, parameter, 0, 1, iso(at), iso(at), 1.0, "success",
       json.dumps([1]), "success", "success"))
    store.db.execute("""INSERT INTO auxiliary_values(block_id,value_json,unit,
      semantic_status,definition_source,decoder_version) VALUES(?,?,?,?,?,?)""",
      (cursor.lastrowid, json.dumps(1), "V", "documented_unverified", "test", "dec"))
    store.db.commit()


def new_store(tmp_path, name="retention.sqlite"):
    return Store(tmp_path / name)


def test_rolling_window_boundaries_latest_knowledge_and_idempotency(tmp_path):
    store = new_store(tmp_path)
    device = "dev"
    cutoff = NOW - timedelta(hours=24)
    add_cycle(store, device, cutoff - timedelta(seconds=1), "expired", audit=True)
    add_cycle(store, device, cutoff, "at-cutoff")
    add_cycle(store, device, cutoff + timedelta(seconds=1), "after-cutoff")
    add_cycle(store, device, NOW - timedelta(minutes=1), "latest")
    result = store.cleanup_expired(iso(cutoff), batch_cycles=10,
                                   max_batches=10, yield_seconds=0)
    assert result["error"] is None
    remaining = {row[0] for row in store.db.execute("SELECT cycle_id FROM cycles")}
    assert remaining == {"at-cutoff", "after-cutoff", "latest"}
    assert not store.db.execute(
        "SELECT 1 FROM provenance_audit WHERE measurement_id IN "
        "(SELECT measurement_id FROM measurements WHERE cycle_id='expired')").fetchone()
    assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    again = store.cleanup_expired(iso(cutoff), batch_cycles=10,
                                  max_batches=10, yield_seconds=0)
    assert again["cycles"] == 0 and again["measurements"] == 0
    assert again["backlog"] is False

    # A cycle older than the window is still kept when it holds the latest
    # observation for an infrequently acquired block.
    add_cycle(store, "dev2", cutoff - timedelta(hours=20), "only-state",
              blocks=("state",))
    add_cycle(store, "dev2", cutoff - timedelta(hours=10), "dev2-latest")
    store.cleanup_expired(iso(cutoff), batch_cycles=10, max_batches=10,
                          yield_seconds=0)
    dev2 = {row[0] for row in store.db.execute(
        "SELECT cycle_id FROM cycles WHERE device_id='dev2'")}
    assert dev2 == {"only-state", "dev2-latest"}
    store.close()


@pytest.mark.parametrize("hours", (6, 12, 24, 48, 168))
def test_every_supported_retention_period(tmp_path, hours):
    store = new_store(tmp_path)
    cutoff = NOW - timedelta(hours=hours)
    add_cycle(store, "dev", cutoff - timedelta(seconds=1), "old")
    add_cycle(store, "dev", cutoff, "boundary")
    add_cycle(store, "dev", cutoff + timedelta(seconds=1), "new")
    add_cycle(store, "dev", NOW - timedelta(minutes=1), "latest")
    result = store.cleanup_expired(iso(cutoff), batch_cycles=10,
                                   max_batches=10, yield_seconds=0)
    assert result["error"] is None
    remaining = {row[0] for row in store.db.execute("SELECT cycle_id FROM cycles")}
    assert remaining == {"boundary", "new", "latest"}, hours
    store.close()


def test_unlimited_policy_never_deletes(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('database = "retention.sqlite"\nretention_hours = "unlimited"\n')
    store = new_store(tmp_path)
    add_cycle(store, "dev", NOW - timedelta(days=400), "ancient")
    store.close()
    manager = RetentionManager(tmp_path / "retention.sqlite", config, None,
                               initial_delay=0)
    result = manager.run_once(now=NOW, enforce_clock_guard=False)
    assert result["skipped"] == "unlimited"
    store = Store(tmp_path / "retention.sqlite")
    assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
    store.close()


def test_latest_metadata_and_diagnostic_observations_survive_retention(tmp_path):
    store = new_store(tmp_path)
    device = "dev"
    cutoff = NOW - timedelta(hours=24)
    add_cycle(store, device, cutoff - timedelta(hours=48), "old-cycle")
    add_cycle(store, device, cutoff - timedelta(hours=24), "latest-cycle")
    # All auxiliary evidence is older than the cutoff.
    add_aux(store, device, "device_metadata", cutoff - timedelta(days=10),
            "meta-old", "serial")
    add_aux(store, device, "device_metadata", cutoff - timedelta(days=5),
            "meta-latest", "firmware")
    add_aux(store, device, "diagnostics_internal", cutoff - timedelta(days=4),
            "diag-old", "leak")
    add_aux(store, device, "diagnostics_internal", cutoff - timedelta(days=2),
            "diag-latest", "temperature")
    result = store.cleanup_expired(iso(cutoff), batch_cycles=10,
                                   max_batches=10, yield_seconds=0)
    assert result["error"] is None
    cycles = {row[0] for row in store.db.execute("SELECT cycle_id FROM cycles")}
    assert cycles == {"latest-cycle"}
    snapshots = {row[0] for row in store.db.execute(
        "SELECT snapshot_id FROM auxiliary_snapshots")}
    # Latest per kind and latest per parameter remain, with original timestamps.
    assert "meta-latest" in snapshots and "diag-latest" in snapshots
    assert "meta-old" in snapshots  # latest observation of the 'serial' parameter
    assert snapshots == {"meta-old", "meta-latest", "diag-old", "diag-latest"}
    for snapshot_id in snapshots:
        row = store.db.execute("SELECT started_at,completed_at FROM auxiliary_snapshots "
                               "WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        assert row[0] < iso(cutoff)
    assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_bounded_cleanup_resumes_and_reuses_sqlite_pages(tmp_path):
    store = new_store(tmp_path)
    start = NOW - timedelta(hours=4)
    for index in range(1500):
        add_cycle(store, "dev", start + timedelta(seconds=index), f"c{index:05d}",
                  measurements=3)
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = (tmp_path / "retention.sqlite").stat().st_size
    cutoff = iso(NOW - timedelta(minutes=1))
    first = store.cleanup_expired(cutoff, batch_cycles=100, max_batches=2,
                                  time_budget_s=30, yield_seconds=0)
    assert first["cycles"] > 0 and first["backlog"] is True
    second = store.cleanup_expired(cutoff, batch_cycles=500, max_batches=20,
                                   time_budget_s=30, yield_seconds=0)
    assert second["backlog"] is False
    remaining = store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0]
    assert remaining >= 1
    free = store.db.execute("PRAGMA freelist_count").fetchone()[0]
    assert free > 0
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    after_delete = (tmp_path / "retention.sqlite").stat().st_size
    assert after_delete == before
    # New observations reuse freed pages instead of growing the file indefinitely.
    for index in range(800):
        add_cycle(store, "dev", NOW + timedelta(seconds=index), f"n{index:05d}",
                  measurements=3)
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    after_reinsert = (tmp_path / "retention.sqlite").stat().st_size
    assert after_reinsert <= after_delete + 4 * 4096, (after_delete, after_reinsert)
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_cleanup_handles_database_busy_and_resumes(tmp_path):
    store = new_store(tmp_path)
    add_cycle(store, "dev", NOW - timedelta(days=2), "old")
    add_cycle(store, "dev", NOW - timedelta(minutes=1), "latest")
    other = Store(tmp_path / "retention.sqlite")
    other.db.execute("BEGIN IMMEDIATE")
    store.db.execute("PRAGMA busy_timeout=50")
    cutoff = iso(NOW - timedelta(hours=24))
    busy = store.cleanup_expired(cutoff, batch_cycles=10, max_batches=10,
                                 yield_seconds=0)
    assert busy["error"] and busy["busy"] is True
    assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 2
    other.db.rollback()
    retried = store.cleanup_expired(cutoff, batch_cycles=10, max_batches=10,
                                    yield_seconds=0)
    assert retried["error"] is None and retried["cycles"] == 1
    assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
    other.close(); store.close()


def test_config_policy_confirmation_persistence_and_clock_guard(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("""database = "retention.sqlite"
# keep this comment
[ems_controller]
enabled = false
""")
    assert parse_retention_hours(24) == 24
    assert parse_retention_hours("unlimited") is None
    with pytest.raises(ValueError):
        parse_retention_hours(7)
    update_retention_setting(config, 48)
    assert load_settings(config).retention_hours == 48
    assert "# keep this comment" in config.read_text()
    manager = RetentionManager(tmp_path / "retention.sqlite", config, 48,
                               initial_delay=0)
    with pytest.raises(RetentionConfirmationRequired):
        manager.apply_policy(6)
    assert manager.apply_policy(6, confirm=True)["hours"] == 6
    assert load_settings(config).retention_hours == 6
    assert manager.apply_policy(48)["hours"] == 48  # longer is non-destructive
    assert manager.apply_policy(None)["hours"] is None
    with pytest.raises(RetentionError):
        manager.apply_policy(9, confirm=True)

    # Finite policy, restart state and forward clock-jump guard.
    manager.set_hours(24)
    store = Store(tmp_path / "retention.sqlite")
    add_cycle(store, "dev", NOW - timedelta(hours=72), "old-a")
    add_cycle(store, "dev", NOW - timedelta(hours=48), "old-b")
    add_cycle(store, "dev", NOW - timedelta(hours=1), "latest")
    store.close()
    first = manager.run_once(now=NOW, enforce_clock_guard=False)
    assert first["error"] is None and first["backlog"] is False
    state = read_state(tmp_path / "retention.sqlite")
    assert state["last_success_at"] and state["last_cutoff_utc"]
    restarted = RetentionManager(tmp_path / "retention.sqlite", config, 24,
                                 initial_delay=0)
    assert restarted.state["last_cutoff_utc"] == state["last_cutoff_utc"]
    restarted.run_once(now=NOW + timedelta(minutes=1), enforce_clock_guard=False)
    jumped = restarted.run_once(now=NOW + timedelta(days=2), enforce_clock_guard=True)
    assert jumped["skipped"] == "clock_jump"
    limited = restarted.run_once(now=NOW + timedelta(days=2),
                                 enforce_clock_guard=False)
    assert limited["limited"] is True
    next_state = read_state(tmp_path / "retention.sqlite")
    assert next_state["last_cutoff_utc"] == iso(NOW + timedelta(minutes=1))
    store = Store(tmp_path / "retention.sqlite")
    assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
    store.close()


def test_storage_report_and_retention_plan_are_cheap_and_explicit(tmp_path):
    store = new_store(tmp_path)
    add_cycle(store, "a", NOW - timedelta(hours=5), "a1")
    add_cycle(store, "b", NOW - timedelta(hours=2), "b1")
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    report = storage_report(tmp_path / "retention.sqlite", 24, read_state(tmp_path / "retention.sqlite"))
    assert report["policy"]["hours"] == 24
    assert report["database"]["bytes"] > 0
    assert report["database"]["page_size"] == 4096
    assert report["database"]["journal_mode"] == "wal"
    assert report["history"]["duration_seconds"] == pytest.approx(3 * 3600, abs=1)
    assert {item["device_id"] for item in report["history"]["devices"]} == {"a", "b"}
    plan = store.retention_plan(iso(NOW - timedelta(hours=3)))
    assert plan["expired_cycles"] == 1
    assert plan["total_cycles"] == 2
    assert plan["estimated_expired_measurements"] == 5
    assert plan["expired_fraction"] == pytest.approx(0.5)
    store.close()


def test_retention_api_validates_and_persists_policy(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("""database = "api.sqlite"
retention_hours = "unlimited"
""")
    store = Store(tmp_path / "api.sqlite")
    add_cycle(store, "dev", NOW - timedelta(hours=30), "old")
    add_cycle(store, "dev", NOW - timedelta(hours=1), "latest")
    store.close()
    settings = load_settings(config)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")

    async def exercise():
        app = create_app(settings, {"dev": catalogue}, tmp_path / "api.sqlite",
                         start_workers=False, config_path=config)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/v1/storage")
            assert response.status == 200
            payload = await response.json()
            assert payload["policy"]["state"] == "unlimited"
            response = await client.post("/api/v1/storage/retention",
                                         json={"hours": 24})
            assert response.status == 409
            response = await client.post("/api/v1/storage/retention",
                                         json={"hours": 24, "confirm": True})
            assert response.status == 200
            assert (await response.json())["policy"]["hours"] == 24
            assert load_settings(config).retention_hours == 24
            response = await client.post("/api/v1/storage/retention",
                                         json={"hours": 48})
            assert response.status == 200
            for rejected in (7, 0, True, "24", 1.5):
                response = await client.post("/api/v1/storage/retention",
                                             json={"hours": rejected, "confirm": True})
                assert response.status == 400, rejected
            response = await client.post("/api/v1/storage/retention",
                                         json={"hours": "unlimited"})
            assert response.status == 200
            assert load_settings(config).retention_hours is None

    asyncio.run(exercise())


def test_acquisition_continues_during_cleanup(tmp_path):
    database = tmp_path / "concurrent.sqlite"
    store = Store(database)
    start = NOW - timedelta(hours=8)
    for index in range(1200):
        add_cycle(store, "dev", start + timedelta(seconds=index), f"old{index:05d}",
                  measurements=3)
    store.close()
    # Recreate through the normal acquisition path so the catalogue and block
    # relationships are realistic.
    settings = load_settings(ROOT / "config.example.toml")
    device = settings.devices[1]
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    acquisition_store = Store(database)
    for index in range(20):
        acquire_cycle(device, HistoryTransport(1000 + index * 10), catalogue,
                      acquisition_store)
    cutoff = iso(NOW - timedelta(hours=24))
    errors = []

    def clean():
        cleanup_store = Store(database)
        try:
            cleanup_store.cleanup_expired(cutoff, batch_cycles=100,
                                          max_batches=20, time_budget_s=20,
                                          yield_seconds=0.005)
        except Exception as exc:
            errors.append(str(exc))
        finally:
            cleanup_store.close()

    thread = threading.Thread(target=clean)
    thread.start()
    durations = []
    for index in range(15):
        started = time.monotonic()
        acquire_cycle(device, HistoryTransport(2000 + index * 10), catalogue,
                      acquisition_store)
        durations.append(time.monotonic() - started)
    thread.join(30)
    assert not thread.is_alive()
    assert errors == []
    assert max(durations) < 3.0, durations
    assert acquisition_store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert acquisition_store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    acquisition_store.close()


def test_simulated_multi_day_recording_stabilizes_database_size(tmp_path):
    """Compressed five-day recording with a one-day window; pages are reused."""
    store = new_store(tmp_path)
    day = timedelta(days=1)
    base = NOW - timedelta(days=5)
    sizes = []
    for index in range(5):
        start = base + day * index
        for offset in range(300):
            add_cycle(store, "dev", start + timedelta(seconds=offset * 60),
                      f"d{index}-{offset:03d}", measurements=3)
        cutoff = iso(start + day - day)
        store.cleanup_expired(cutoff, batch_cycles=200, max_batches=20,
                              time_budget_s=30, yield_seconds=0)
        store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        sizes.append((tmp_path / "retention.sqlite").stat().st_size)
    # The first window allocates the working set; later days reuse its pages.
    assert sizes[-1] <= sizes[2] + 4 * 4096, sizes
    assert store.db.execute("PRAGMA freelist_count").fetchone()[0] > 0
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_background_thread_runs_cleanup_and_stops(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('database = "thread.sqlite"\nretention_hours = 24\n')
    store = Store(tmp_path / "thread.sqlite")
    add_cycle(store, "dev", NOW - timedelta(days=3), "old")
    add_cycle(store, "dev", datetime.now(timezone.utc) - timedelta(minutes=1), "latest")
    store.close()
    manager = RetentionManager(tmp_path / "thread.sqlite", config, 24,
                               cleanup_interval=0.05, initial_delay=0,
                               max_batches=10)
    manager.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if read_state(tmp_path / "thread.sqlite").get("last_success_at"):
                break
            time.sleep(0.02)
        assert read_state(tmp_path / "thread.sqlite").get("last_success_at")
    finally:
        manager.close()
    assert manager._thread is None
    store = Store(tmp_path / "thread.sqlite")
    assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
    store.close()


def test_latest_success_is_preserved_even_when_a_newer_failure_exists(tmp_path):
    store = new_store(tmp_path)
    cutoff = NOW - timedelta(hours=24)
    add_cycle(store, "dev", cutoff - timedelta(hours=10), "last-success")
    # Same block name, newer failure outcome; both cycles are older than cutoff.
    store.db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
      catalogue_id,catalogue_version,decoder_version,overrun,communication_outcome,
      catalogue_compatibility_status) VALUES(?,?,?,?,?,?,?,?,?,?)""",
      ("failure", "dev", iso(cutoff - timedelta(hours=9)),
       iso(cutoff - timedelta(hours=9)), "cat", "1", "dec", 0,
       "connection_error", "unverified"))
    store.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,
      register_count,request_started_at,response_received_at,latency_ms,outcome,
      error,decode_outcome,storage_outcome) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
      ("failure", "dev", "ac", 0, 10, iso(cutoff - timedelta(hours=9)), None,
       None, "connection_error", "timeout", "not_attempted", "success"))
    store.db.commit()
    result = store.cleanup_expired(iso(cutoff), batch_cycles=10, max_batches=10,
                                   yield_seconds=0)
    assert result["error"] is None
    remaining = {row[0] for row in store.db.execute("SELECT cycle_id FROM cycles")}
    assert remaining == {"last-success", "failure"}
    store.close()
