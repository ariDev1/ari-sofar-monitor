"""Focused synthetic Phase 8.2D storage footprint/read-only/compaction tests.

All databases, backups and capacity mocks are isolated under pytest tmp_path.
No production config/database/service/hardware is contacted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ari_sofar.backup import (
    BackupError, check_database, compact_database, create_backup,
    restore_backup,
)
from ari_sofar.control.activity import operating_state_transitions
from ari_sofar.local_acquisition.ram_first import SummaryStore
from ari_sofar.local_acquisition.recorder import LocalAcquisitionRecorder
from ari_sofar.local_acquisition.ram_first import SessionManager
from ari_sofar.retention import (
    REUSABLE_WARNING_MIN_BYTES, REUSABLE_WARNING_RATIO,
    _substantial_reusable_space, plan_retention, storage_report,
)
from ari_sofar.storage import (
    JOURNAL_SIZE_LIMIT_BYTES, WAL_AUTOCHECKPOINT_PAGES, Store,
)
from ari_sofar.storage_support import (
    WAL_DATABASE_SHM_SIDECAR_ABSENT, ReadOnlySqliteUnavailable,
)
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]


def _file_state(path: Path) -> dict:
    return {
        "bytes": path.read_bytes(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size": path.stat().st_size,
    }


def _remove_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        if candidate.exists():
            candidate.unlink()


def _assert_no_sidecars(path: Path) -> None:
    assert not Path(str(path) + "-wal").exists()
    assert not Path(str(path) + "-shm").exists()


def _snapshot_dir(directory: Path) -> dict[str, tuple[int, str]]:
    return {
        item.name: (item.stat().st_size,
                    hashlib.sha256(item.read_bytes()).hexdigest())
        for item in directory.iterdir() if item.is_file()
    }


def _closed_wal_store(path: Path, *, legacy_auto_vacuum: bool = False) -> None:
    store = Store(path)
    if legacy_auto_vacuum:
        store.db.execute("PRAGMA auto_vacuum=OFF")
        store.db.execute("VACUUM")
    store.db.execute(
        "CREATE TABLE IF NOT EXISTS synthetic_payload("
        "id INTEGER PRIMARY KEY, body BLOB NOT NULL)")
    store.db.executemany(
        "INSERT INTO synthetic_payload(body) VALUES(?)",
        [(b"x" * 4000,) for _ in range(80)])
    store.db.commit()
    store.close()
    _remove_sidecars(path)


def _make_schema_source(path: Path) -> None:
    store = Store(path)
    try:
        store.db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,
          completed_at,catalogue_id,catalogue_version,decoder_version,
          communication_outcome) VALUES('c1','dev','2026-01-01T00:00:00+00:00',
          '2026-01-01T00:00:01+00:00','cat','1','dec','success')""")
        store.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,
          start_address,register_count,request_started_at,response_received_at,
          outcome,raw_words_json) VALUES('c1','dev','ac',0,1,
          '2026-01-01T00:00:00+00:00','2026-01-01T00:00:01+00:00',
          'success','[1]')""")
        store.db.commit()
    finally:
        store.close()


# ---------------------------------------------------------------------------
# STG-06: missing-WAL/SHM sidecar guard, no filesystem side effects
# ---------------------------------------------------------------------------

def test_retention_storage_report_and_plan_missing_sidecar_no_mutation(tmp_path):
    database = tmp_path / "retention.sqlite"
    _make_schema_source(database)
    _assert_no_sidecars(database)
    before_main = _file_state(database)
    before_dir = _snapshot_dir(tmp_path)
    report = storage_report(database, 24)
    assert report["database"]["details_status"] == "unavailable"
    assert report["database"]["details_reason"] == (
        WAL_DATABASE_SHM_SIDECAR_ABSENT)
    assert any(WAL_DATABASE_SHM_SIDECAR_ABSENT in notice
               for notice in report["notices"])
    assert report["history"]["devices"] == []
    _assert_no_sidecars(database)
    assert _file_state(database) == before_main
    assert _snapshot_dir(tmp_path) == before_dir

    cutoff = datetime(2026, 2, 1, tzinfo=timezone.utc).isoformat()
    with pytest.raises(ReadOnlySqliteUnavailable) as excinfo:
        plan_retention(database, cutoff)
    assert excinfo.value.reason == WAL_DATABASE_SHM_SIDECAR_ABSENT
    _assert_no_sidecars(database)
    assert _file_state(database) == before_main
    assert _snapshot_dir(tmp_path) == before_dir


def test_ram_first_summary_query_status_and_session_history_no_side_effects(
        tmp_path):
    summary_path = tmp_path / "summaries.sqlite3"
    store = SummaryStore(summary_path, device_id="dev")
    store.db.execute("""INSERT INTO summary_rows(
        device_id,resolution,bucket_start,channel,unit,value,sample_count,
        covered_seconds,expected_seconds,gap_count,quality)
        VALUES('dev','minute','2026-01-01T00:00:00+00:00','battery1_power','W',
        100.0,2,60.0,60.0,0,'complete')""")
    store.db.commit()
    store.close()
    _remove_sidecars(summary_path)
    _assert_no_sidecars(summary_path)
    summary_before = _file_state(summary_path)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    before_dir = _snapshot_dir(tmp_path)
    query = store.query(start=start, end=end, channels=["battery1_power"],
                        limit=10, after=None)
    assert query["samples"] == []
    assert query["available"] is False
    assert query["unavailable_reason"] == WAL_DATABASE_SHM_SIDECAR_ABSENT
    assert WAL_DATABASE_SHM_SIDECAR_ABSENT in (query["query_error"] or "")
    status = store.status()
    assert status["counts"] == {"minute": 0, "hour": 0, "day": 0}
    assert status["available"] is False
    assert status["unavailable_reason"] == WAL_DATABASE_SHM_SIDECAR_ABSENT
    return_value = store.query(
        start=start, end=end, channels=None, limit=10, after=None)
    assert return_value["samples"] == []
    _assert_no_sidecars(summary_path)
    assert _file_state(summary_path) == summary_before
    assert _snapshot_dir(tmp_path) == before_dir

    session_dir = tmp_path / "sessions"
    session_dir.mkdir()
    session_id = "abc123"
    session_path = session_dir / f"session-{session_id}.sqlite3"
    recorder = LocalAcquisitionRecorder(
        session_path, device_id="dev", catalogue_id="cat",
        catalogue_version="1")
    recorder.close()
    _remove_sidecars(session_path)
    session_before = _file_state(session_path)
    manager = SessionManager(
        directory=session_dir, device_id="dev", catalogue_id="cat",
        catalogue_version="1",
        wall_clock=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    session_before_dir = _snapshot_dir(session_dir)
    history = manager.history(
        session_id, start=datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(),
        end=datetime(2026, 1, 1, 1, tzinfo=timezone.utc).isoformat(),
        limit=10)
    assert history["samples"] == []
    assert history["available"] is False
    assert history["unavailable_reason"] == WAL_DATABASE_SHM_SIDECAR_ABSENT
    _assert_no_sidecars(session_path)
    assert _file_state(session_path) == session_before
    assert _snapshot_dir(session_dir) == session_before_dir


def test_web_queries_and_activity_reader_missing_sidecar_no_side_effects(
        tmp_path):
    # A WAL file present WITHOUT its SHM sidecar is an unsafe/live-WAL state;
    # query and activity readers must return unavailable/empty without
    # touching the filesystem or creating the missing SHM.
    live = tmp_path / "live-queries.sqlite"
    source = tmp_path / "queries.sqlite"
    connection = sqlite3.connect(live)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute(
            "CREATE TABLE wal_marker(id INTEGER PRIMARY KEY, body BLOB)")
        connection.execute(
            "INSERT INTO wal_marker(body) VALUES(?)", (b"x" * 4000,))
        connection.commit()
        wal = Path(str(live) + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0
        source.write_bytes(live.read_bytes())
        Path(str(source) + "-wal").write_bytes(wal.read_bytes())
    finally:
        connection.close()
    _remove_sidecars(live)
    assert Path(str(source) + "-wal").is_file()
    assert not Path(str(source) + "-shm").exists()
    before_main = _file_state(source)
    before_wal = _file_state(Path(str(source) + "-wal"))
    before_dir = _snapshot_dir(tmp_path)
    queries = EvidenceQueries(source)
    latest = queries.latest("dev")
    assert latest["cycle"] is None
    assert latest["measurements"] == []
    assert latest["available"] is False
    assert latest["unavailable_reason"] == WAL_DATABASE_SHM_SIDECAR_ABSENT
    assert queries.last_read_unavailable_reason == WAL_DATABASE_SHM_SIDECAR_ABSENT
    history = queries.history("dev", "battery1_power",
                              "2026-01-01T00:00:00+00:00",
                              "2026-01-02T00:00:00+00:00", 100)
    assert history["samples"] == []
    assert history["available"] is False
    assert history["unavailable_reason"] == WAL_DATABASE_SHM_SIDECAR_ABSENT

    transitions, truncated = operating_state_transitions(
        source, "dev", limit=10)
    assert transitions == [] and truncated is False
    assert not Path(str(source) + "-shm").exists()
    assert _file_state(source) == before_main
    assert _file_state(Path(str(source) + "-wal")) == before_wal
    assert _snapshot_dir(tmp_path) == before_dir


def test_clean_closed_wal_main_file_read_is_side_effect_free(tmp_path):
    # Existing Viewer/query tests create a Store, close it and then query the
    # cleanly closed WAL-header main file (no -wal/-shm sidecars).  That is
    # not a live WAL database; it must remain readable without side effects.
    database = tmp_path / "clean-closed-queries.sqlite"
    _make_schema_source(database)
    _assert_no_sidecars(database)
    before = _file_state(database)
    before_dir = _snapshot_dir(tmp_path)
    queries = EvidenceQueries(database)
    latest = queries.latest("dev")
    assert latest["cycle"] is not None
    assert latest.get("available", True) is True
    history = queries.history("dev", "ac", 
                              "2026-01-01T00:00:00+00:00",
                              "2026-01-02T00:00:00+00:00", 100)
    assert "available" not in history or history["available"] is not False
    _assert_no_sidecars(database)
    assert _file_state(database) == before
    assert _snapshot_dir(tmp_path) == before_dir


def test_backup_check_database_refuses_wal_with_shm_missing_no_side_effects(
        tmp_path):
    live = tmp_path / "live.sqlite"
    connection = sqlite3.connect(live)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute(
            "CREATE TABLE wal_marker(id INTEGER PRIMARY KEY, body BLOB)")
        connection.execute(
            "INSERT INTO wal_marker(body) VALUES(?)", (b"x" * 4000,))
        connection.commit()
        wal = Path(str(live) + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0
        target = tmp_path / "partial-sidecars.sqlite"
        target.write_bytes(live.read_bytes())
        Path(str(target) + "-wal").write_bytes(wal.read_bytes())
    finally:
        connection.close()
    _remove_sidecars(live)
    assert not Path(str(target) + "-shm").exists()
    before_dir = _snapshot_dir(tmp_path)
    before_main = _file_state(target)
    before_wal = _file_state(Path(str(target) + "-wal"))
    with pytest.raises(BackupError, match="unavailable|no -shm"):
        check_database(target, full=False, foreign_keys=True)
    assert not Path(str(target) + "-shm").exists()
    assert _file_state(target) == before_main
    assert _file_state(Path(str(target) + "-wal")) == before_wal
    assert _snapshot_dir(tmp_path) == before_dir

    # A cleanly closed WAL-header database with no WAL/SHM sidecars is
    # inspected main-file-only without creating sidecars.
    clean = tmp_path / "clean-closed.sqlite"
    _make_schema_source(clean)
    _remove_sidecars(clean)
    before_clean = _file_state(clean)
    before_clean_dir = _snapshot_dir(tmp_path)
    report = check_database(clean, full=False, foreign_keys=True)
    assert report["ok"] is True
    _assert_no_sidecars(clean)
    assert _file_state(clean) == before_clean
    assert _snapshot_dir(tmp_path) == before_clean_dir


# ---------------------------------------------------------------------------
# STG-01: backup/restore capacity preflight and actionable storage guidance
# ---------------------------------------------------------------------------

def _fake_disk_usage(*, free: int, total: int = 4 * 1024 ** 3):
    return SimpleNamespace(total=total, used=max(0, total - free), free=free)


def test_create_and_restore_backup_refuse_low_disk_before_creating_files(
        tmp_path, monkeypatch):
    source = tmp_path / "source.sqlite"
    _make_schema_source(source)
    _remove_sidecars(source)
    backup_dir = tmp_path / "backup-dir"
    backup_dir.mkdir()
    before_source = _file_state(source)
    monkeypatch.setattr(
        "ari_sofar.backup.shutil.disk_usage",
        lambda _path: _fake_disk_usage(free=1024, total=4 * 1024 ** 3))
    destination = backup_dir / "snapshot.sqlite"
    with pytest.raises(BackupError) as excinfo:
        create_backup(source, destination)
    message = str(excinfo.value)
    assert "required" in message and "available" in message
    assert "shortfall" in message
    assert "external or alternate destination" in message
    assert not list(backup_dir.iterdir())
    assert _file_state(source) == before_source
    _assert_no_sidecars(source)

    # Explicit reserve override still refuses when only output bytes are not
    # available, and leaves no temp/destination/metadata files.
    monkeypatch.setattr(
        "ari_sofar.backup.shutil.disk_usage",
        lambda _path: _fake_disk_usage(free=1, total=4096))
    with pytest.raises(BackupError, match="Insufficient destination space"):
        create_backup(source, destination, minimum_reserve_bytes=0,
                      reserve_fraction=0)
    assert not list(backup_dir.iterdir())

    monkeypatch.undo()
    backup = tmp_path / "valid-backup.sqlite"
    metadata = create_backup(source, backup)
    assert backup.is_file() and metadata["verification"]["ok"] is True
    assert os.stat(backup).st_mode & 0o777 == 0o600
    assert Path(str(backup) + ".backup.json").is_file()
    # Backup is self-contained rollback-journal mode and leaves no sidecars.
    assert backup.read_bytes()[18:20] == b"\x01\x01"
    _assert_no_sidecars(backup)
    restored_dir = tmp_path / "restore-dir"
    restored_dir.mkdir()
    monkeypatch.setattr(
        "ari_sofar.backup.shutil.disk_usage",
        lambda _path: _fake_disk_usage(free=0, total=1024))
    with pytest.raises(BackupError) as restore_error:
        restore_backup(backup, restored_dir / "restored.sqlite")
    assert "external or alternate destination" in str(restore_error.value)
    assert not list(restored_dir.iterdir())


def test_backup_cli_low_disk_error_path_is_clean(tmp_path, monkeypatch, capsys):
    from ari_sofar.cli import main
    source = tmp_path / "cli-source.sqlite"
    _make_schema_source(source)
    _remove_sidecars(source)
    config = tmp_path / "config.toml"
    config.write_text(
        (ROOT / "config.example.toml").read_text().replace(
            'database = "ari-sofar.sqlite"', f'database = "{source}"'))
    backup_dir = tmp_path / "cli-backup-dir"
    backup_dir.mkdir()
    monkeypatch.setattr(
        "ari_sofar.backup.shutil.disk_usage",
        lambda _path: _fake_disk_usage(free=0, total=1024))
    destination = backup_dir / "cli-output.sqlite"
    assert main(["--config", str(config), "backup", "--output",
                 str(destination)]) == 2
    captured = capsys.readouterr()
    assert "Insufficient destination space" in captured.err
    assert "required" in captured.err and "shortfall" in captured.err
    assert not list(backup_dir.iterdir())


def test_storage_report_reusable_warning_uses_32_mib_absolute_and_20_percent_relative(
        tmp_path, monkeypatch):
    mib = 1024 * 1024
    assert REUSABLE_WARNING_MIN_BYTES == 32 * mib
    assert REUSABLE_WARNING_RATIO == 0.20
    # Typical 1-2 MiB cleanup churn on the compacted measurement DB must not
    # trigger the absolute warning threshold.
    assert not _substantial_reusable_space(2 * mib, 155 * mib)
    assert not _substantial_reusable_space(30 * mib, 155 * mib)
    # 32 MiB absolute threshold still triggers regardless of allocation size.
    assert _substantial_reusable_space(32 * mib, 1000 * mib)
    # Relative 20% threshold still triggers below 32 MiB, and just below the
    # boundary does not.
    assert _substantial_reusable_space(20 * mib, 100 * mib)
    assert not _substantial_reusable_space(20 * mib - 1, 100 * mib)

    database = tmp_path / "relative-threshold.sqlite"
    store = Store(database)
    try:
        store.db.execute("""CREATE TABLE IF NOT EXISTS payload(
            id INTEGER PRIMARY KEY, body BLOB NOT NULL)""")
        store.db.executemany("INSERT INTO payload(body) VALUES(?)",
                             [(b"z" * 4000,) for _ in range(400)])
        store.db.execute("DELETE FROM payload")
        store.db.commit()
        monkeypatch.setattr(
            "ari_sofar.retention.shutil.disk_usage",
            lambda _path: _fake_disk_usage(free=10 * 1024 ** 3,
                                           total=100 * 1024 ** 3))
        report = storage_report(database, 24)
    finally:
        store.close()
    assert report["database"]["reusable_bytes"] > 0
    assert any("reusable/freelist pages are substantial" in warning
               for warning in report["warnings"])


def test_storage_report_actionable_low_disk_and_compaction_guidance(
        tmp_path, monkeypatch):
    database = tmp_path / "guidance.sqlite"
    store = Store(database)
    try:
        store.db.execute("""CREATE TABLE IF NOT EXISTS payload(
            id INTEGER PRIMARY KEY, body BLOB NOT NULL)""")
        store.db.executemany("INSERT INTO payload(body) VALUES(?)",
                             [(b"z" * 4000,) for _ in range(400)])
        store.db.execute("DELETE FROM payload")
        store.db.commit()
        monkeypatch.setattr(
            "ari_sofar.retention.shutil.disk_usage",
            lambda _path: _fake_disk_usage(free=1024, total=4 * 1024 ** 3))
        report = storage_report(database, 24)
    finally:
        store.close()
    warnings = " ".join(report["warnings"])
    assert "critically low" in warnings
    assert "external or alternate backup destination" in warnings
    assert "offline" in warnings and "compaction" in warnings
    assert "auto-VACUUM" in warnings or "automatic VACUUM" in warnings
    assert report["database"]["details_status"] == "ok"
    assert report["database"]["reusable_bytes"] > 0


# ---------------------------------------------------------------------------
# STG-07: explicit WAL policy, incremental auto-vacuum on new stores,
# offline compaction and measured write reduction
# ---------------------------------------------------------------------------

def test_store_new_policy_and_legacy_auto_vacuum_preservation(tmp_path):
    fresh = tmp_path / "fresh.sqlite"
    store = Store(fresh)
    try:
        assert store.db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert store.db.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert store.db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 4096
        assert WAL_AUTOCHECKPOINT_PAGES == 4096
        assert store.db.execute("PRAGMA journal_size_limit").fetchone()[0] == (
            JOURNAL_SIZE_LIMIT_BYTES)
        assert JOURNAL_SIZE_LIMIT_BYTES == 64 * 1024 * 1024
        assert store.db.execute("PRAGMA page_size").fetchone()[0] == 4096
        assert store.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        checkpoint = store.checkpoint_passive()
        assert checkpoint["ok"] is True and checkpoint["mode"] == "PASSIVE"
    finally:
        store.close()

    legacy = tmp_path / "legacy.sqlite"
    _closed_wal_store(legacy, legacy_auto_vacuum=True)
    reopened = Store(legacy)
    try:
        assert reopened.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
        assert reopened.db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 4096
    finally:
        reopened.close()


def test_offline_compaction_preserves_evidence_schema_and_source(tmp_path,
                                                                 monkeypatch):
    source = tmp_path / "legacy.sqlite"
    _closed_wal_store(source, legacy_auto_vacuum=True)
    cleanup_store = Store(source)
    try:
        cleanup_store.db.execute(
            "DELETE FROM synthetic_payload WHERE id > 10")
        cleanup_store.db.commit()
        cleanup_store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        cleanup_store.close()
    _remove_sidecars(source)
    source_before = _file_state(source)
    source_mtime = source.stat().st_mtime_ns
    _assert_no_sidecars(source)
    destination = tmp_path / "compacted.sqlite"
    report = compact_database(source, destination, full_check=True)
    assert destination.is_file()
    assert os.stat(destination).st_mode & 0o777 == 0o600
    assert destination.stat().st_size < source.stat().st_size
    assert report["format"] == "ari-sofar-sqlite-compaction/1"
    assert report["evidence_unchanged"] is True
    assert report["evidence_sha256_before"] == report["evidence_sha256_after"]
    assert report["auto_vacuum_before"] == 0
    assert report["auto_vacuum_after"] == 0
    assert report["verification"]["ok"] is True
    assert report["schema_version"] == 9
    assert report["source_unchanged"] is True
    assert report["vacuum_requires_writable_temp"] is True
    assert check_database(destination, full=True)["ok"] is True
    # Source bytes, mtime and sidecar absence are untouched.
    assert _file_state(source) == source_before
    assert source.stat().st_mtime_ns == source_mtime
    _assert_no_sidecars(source)
    _assert_no_sidecars(destination)
    destination_conn = sqlite3.connect(destination)
    try:
        assert destination_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert destination_conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert destination_conn.execute(
            "SELECT count(*) FROM synthetic_payload").fetchone()[0] == 10
        assert destination_conn.execute(
            "PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    finally:
        destination_conn.close()

    # Existing destination is refused and left unchanged.
    existing_bytes = destination.read_bytes()
    with pytest.raises(BackupError, match="refusing to overwrite"):
        compact_database(source, destination)
    assert destination.read_bytes() == existing_bytes

    # Capacity refusal happens before creating temp/destination files.
    low_dir = tmp_path / "low-capacity"
    low_dir.mkdir()
    monkeypatch.setattr(
        "ari_sofar.backup.shutil.disk_usage",
        lambda _path: _fake_disk_usage(free=0, total=1024))
    with pytest.raises(BackupError, match="Insufficient destination space"):
        compact_database(source, low_dir / "out.sqlite")
    assert not list(low_dir.iterdir())
    _assert_no_sidecars(source)
    assert _file_state(source) == source_before

    # Optional rebuild with incremental auto-vacuum only affects the NEW copy.
    monkeypatch.undo()
    rebuilt = tmp_path / "rebuilt.sqlite"
    report = compact_database(
        source, rebuilt, full_check=True,
        enable_incremental_auto_vacuum=True)
    assert report["auto_vacuum_before"] == 0
    assert report["auto_vacuum_after"] == 2
    rebuilt_conn = sqlite3.connect(rebuilt)
    try:
        assert rebuilt_conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    finally:
        rebuilt_conn.close()
    source_reopened = Store(source)
    try:
        # Existing source auto_vacuum remains unchanged.
        assert source_reopened.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
    finally:
        source_reopened.close()


def test_compact_cli_writes_new_database_and_refuses_overwrite(tmp_path, capsys):
    from ari_sofar.cli import main
    source = tmp_path / "cli-compact-source.sqlite"
    _make_schema_source(source)
    _remove_sidecars(source)
    destination = tmp_path / "cli-compacted.sqlite"
    assert main(["compact", "--source", str(source), "--output",
                 str(destination), "--full-check"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["evidence_unchanged"] is True
    assert destination.is_file()
    assert main(["compact", "--source", str(source), "--output",
                 str(destination)]) == 2
    assert "refusing to overwrite" in capsys.readouterr().err


def test_synthetic_steady_state_write_bytes_reduced_vs_baseline_1000():
    tool = ROOT / "tools/bench_phase8_2d_storage.py"
    result = subprocess.run(
        [sys.executable, str(tool), "--json"],
        check=True, capture_output=True, text=True, timeout=120)
    payload = json.loads(result.stdout)
    baseline = payload["baseline"]
    new = payload["new"]
    if baseline["write_bytes"] is None or new["write_bytes"] is None:
        pytest.skip("/proc/self/io wchar unavailable in this environment")
    assert baseline["configured_pragmas"]["wal_autocheckpoint"] == 1000
    assert new["configured_pragmas"]["wal_autocheckpoint"] == 4096
    assert new["configured_pragmas"]["journal_size_limit"] == (
        JOURNAL_SIZE_LIMIT_BYTES)
    assert new["configured_pragmas"]["synchronous"] == 2
    assert baseline["write_bytes"] > 0 and new["write_bytes"] > 0
    assert payload["reduction_fraction"] is not None
    assert payload["reduction_fraction"] >= 0.10, payload

def test_shm_only_wal_sidecar_is_refused_without_creating_wal(tmp_path):
    clean = tmp_path / "clean.sqlite"
    _make_schema_source(clean)
    _remove_sidecars(clean)
    target = tmp_path / "shm-only.sqlite"
    target.write_bytes(clean.read_bytes())
    Path(str(target) + "-shm").write_bytes(b"")
    before = _snapshot_dir(tmp_path)
    report = storage_report(target, 24)
    assert report["database"]["details_status"] == "unavailable"
    assert report["database"]["details_reason"] == WAL_DATABASE_SHM_SIDECAR_ABSENT
    queries = EvidenceQueries(target)
    latest = queries.latest("dev")
    assert latest["available"] is False
    # Guard must not let SQLite recreate a missing -wal when -shm exists.
    assert not Path(str(target) + "-wal").exists()
    assert Path(str(target) + "-shm").exists()
    assert _snapshot_dir(tmp_path) == before


def test_fresh_store_incremental_reclaim_reduces_freelist(tmp_path):
    database = tmp_path / "incremental.sqlite"
    store = Store(database)
    try:
        assert store.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        store.db.execute(
            "CREATE TABLE reclaim_payload(id INTEGER PRIMARY KEY, body BLOB)")
        store.db.executemany(
            "INSERT INTO reclaim_payload(body) VALUES(?)",
            [(b"r" * 4000,) for _ in range(180)])
        store.db.commit()
        store.db.execute("DELETE FROM reclaim_payload")
        store.db.commit()
        result = store.incremental_reclaim(64)
        assert result["ok"] is True
        assert result["auto_vacuum"] == 2
        assert result["freelist_before"] is not None
        assert result["freelist_after"] is not None
        assert result["reclaimed_pages"] > 0
        assert result["freelist_after"] < result["freelist_before"]
    finally:
        store.close()


def test_legacy_store_incremental_reclaim_skips_without_changing_policy(tmp_path):
    database = tmp_path / "legacy-no-auto-vacuum.sqlite"
    _closed_wal_store(database, legacy_auto_vacuum=True)
    store = Store(database)
    try:
        result = store.incremental_reclaim(64)
        assert result["ok"] is True
        assert result["skipped"] == "auto_vacuum_not_incremental"
        assert result["reclaimed_pages"] == 0
        assert store.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
    finally:
        store.close()
