"""v0.9.2 database backup, integrity checking and restore fixtures (isolated)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.backup import (BackupError, check_database, create_backup,
                              restore_backup)
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import SCHEMA_VERSION, Store
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")


class SyntheticTransport:
    def __init__(self, value=100):
        self.value = value

    def read_holding_registers(self, address, count):
        if address == 0x0480:
            words = [0] * count
            words[:4] = [0xFFFF] * 4
            words[5] = self.value
            words[13] = 2300
            words[14] = 100
            words[15] = self.value
            return words
        return [self.value % 65536] * count

    def disconnect(self):
        pass


def _seed(path: Path, cycles: int = 4, *, aux: bool = True) -> None:
    store = Store(path)
    try:
        for index in range(cycles):
            acquire_cycle(DEVICE, SyntheticTransport(100 + index), CATALOGUE, store)
        if aux:
            when = "2026-12-16T10:00:00+00:00"
            store.begin_auxiliary("snap-1", DEVICE.id, "diagnostics_energy",
                                  when, "aux-cat", "1", "aux-decoder",
                                  status="completed")
            block_id = store.add_auxiliary_block(
                "snap-1", "pv_energy_today",
                BlockResult("pv_energy_today", 0x0684, 2, __import__(
                    "datetime").datetime.fromisoformat(when),
                    __import__("datetime").datetime.fromisoformat(when),
                    1.0, (0, 100), "success"))
            store.add_auxiliary_value(block_id, 1.0, "kWh",
                                      "test", "documented_unverified",
                                      "synthetic", "aux-decoder")
            store.finish_auxiliary("snap-1", when, status="completed")
    finally:
        store.close()


def _evidence_fingerprints(path: Path):
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = {
            "schema": connection.execute(
                "SELECT version FROM schema_info LIMIT 1").fetchone()[0],
            "cycles": connection.execute(
                "SELECT cycle_id,device_id,started_at,completed_at,catalogue_id,"
                "catalogue_version,communication_outcome FROM cycles "
                "ORDER BY cycle_id").fetchall(),
            "blocks": connection.execute(
                "SELECT block_id,cycle_id,device_id,name,start_address,"
                "register_count,request_started_at,response_received_at,outcome,"
                "raw_words_json,catalogue_id,catalogue_version,decoder_version "
                "FROM blocks ORDER BY block_id").fetchall(),
            "measurements": connection.execute(
                "SELECT measurement_id,cycle_id,device_id,name,raw_address,"
                "raw_words_json,value,unit,decoder_version,semantic_status,"
                "catalogue_version,block_id,catalogue_id,request_started_at,"
                "response_received_at FROM measurements "
                "ORDER BY measurement_id").fetchall(),
            "aux": connection.execute(
                "SELECT b.block_id,b.snapshot_id,b.parameter_id,b.raw_words_json,"
                "v.value_json,v.unit FROM auxiliary_blocks b LEFT JOIN "
                "auxiliary_values v ON v.block_id=b.block_id ORDER BY b.block_id"
            ).fetchall(),
        }
        digest = hashlib.sha256()
        for key in sorted(rows):
            digest.update(key.encode())
            digest.update(json.dumps(rows[key], sort_keys=True,
                                     default=str).encode())
        return digest.hexdigest(), rows
    finally:
        connection.close()


def test_backup_verify_restore_preserves_schema_evidence_hashes_and_queries(
        tmp_path):
    source = tmp_path / "source.sqlite"
    _seed(source)
    original_hash, original_rows = _evidence_fingerprints(source)
    assert original_rows["schema"] == SCHEMA_VERSION == 9
    destination = tmp_path / "backup" / "snapshot.sqlite"
    destination.parent.mkdir()
    metadata = create_backup(source, destination, full_check=True)
    assert destination.is_file()
    assert os.stat(destination).st_mode & 0o777 == 0o600
    metadata_path = Path(str(destination) + ".backup.json")
    assert metadata_path.is_file()
    assert os.stat(metadata_path).st_mode & 0o777 == 0o600
    stored_metadata = json.loads(metadata_path.read_text())
    assert stored_metadata["schema_version"] == SCHEMA_VERSION
    assert stored_metadata["source_database"] == str(source.resolve())
    assert stored_metadata["backup_database"] == str(destination.resolve())
    assert stored_metadata["verification"]["ok"] is True
    assert "source_database" in metadata and "backup_database" in metadata
    assert _evidence_fingerprints(source) == (original_hash, original_rows)
    backup_hash, backup_rows = _evidence_fingerprints(destination)
    assert backup_hash == original_hash
    assert backup_rows == original_rows

    report = check_database(destination, full=True)
    assert report["ok"] is True
    assert report["schema"]["schema_version"] == 9
    assert report["checks"]["integrity_check"]["ok"] is True
    assert report["checks"]["foreign_key_check"]["ok"] is True
    assert "cost_note" in report["checks"]["quick_check"] if "quick_check" in report["checks"] else True

    restored = tmp_path / "restored" / "copy.sqlite"
    restored.parent.mkdir()
    restore_report = restore_backup(destination, restored, full_check=True)
    assert restore_report["schema_version"] == 9
    assert os.stat(restored).st_mode & 0o777 == 0o600
    assert _evidence_fingerprints(restored) == (original_hash, original_rows)

    # Historical queries and exports match after restore.
    source_queries = EvidenceQueries(source)
    restored_queries = EvidenceQueries(restored)
    assert restored_queries.latest(DEVICE.id) == source_queries.latest(DEVICE.id)
    source_store = Store(source)
    restored_store = Store(restored)
    try:
        from io import StringIO
        for exporter in ("export_csv", "export_raw_csv", "export_raw_jsonl",
                         "export_calculated_csv", "export_calculated_jsonl"):
            first, second = StringIO(), StringIO()
            getattr(source_store, exporter)(DEVICE.id, first)
            getattr(restored_store, exporter)(DEVICE.id, second)
            assert second.getvalue() == first.getvalue(), exporter
    finally:
        source_store.close()
        restored_store.close()


def test_backup_refuses_overwrite_and_cleans_incomplete_files(tmp_path,
                                                                monkeypatch):
    source = tmp_path / "source.sqlite"
    _seed(source, cycles=2, aux=False)
    destination = tmp_path / "backup.sqlite"
    destination.write_text("existing")
    with pytest.raises(BackupError, match="refusing to overwrite"):
        create_backup(source, destination)
    assert destination.read_text() == "existing"
    destination.unlink()

    # An incomplete backup leaves no destination or temporary files behind.
    def fail_verification(*args, **kwargs):
        raise RuntimeError("injected verification failure")
    monkeypatch.setattr("ari_sofar.backup.check_database", fail_verification)
    with pytest.raises(RuntimeError, match="injected verification failure"):
        create_backup(source, destination)
    assert not destination.exists()
    assert not Path(str(destination) + ".backup.json").exists()
    assert not [path for path in tmp_path.iterdir()
                if path.name.startswith(".backup.sqlite")]


def test_restore_never_overwrites_and_rejects_invalid_sources(tmp_path):
    source = tmp_path / "source.sqlite"
    _seed(source, cycles=2, aux=False)
    backup = tmp_path / "snapshot.sqlite"
    create_backup(source, backup)
    destination = tmp_path / "restored.sqlite"
    destination.write_text("keep")
    with pytest.raises(BackupError, match="refusing to overwrite"):
        restore_backup(backup, destination)
    assert destination.read_text() == "keep"
    with pytest.raises(BackupError, match="does not exist"):
        restore_backup(tmp_path / "missing.sqlite", tmp_path / "new.sqlite")
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"not a sqlite database")
    with pytest.raises(BackupError):
        restore_backup(corrupt, tmp_path / "new-corrupt.sqlite")
    assert not (tmp_path / "new-corrupt.sqlite").exists()


def test_backup_while_simulated_acquisition_writes_is_consistent(tmp_path):
    database = tmp_path / "live.sqlite"
    _seed(database, cycles=2, aux=False)
    stop = threading.Event()
    errors = []
    written = [0]

    def writer():
        store = Store(database)
        try:
            index = 0
            while not stop.is_set() and index < 30:
                acquire_cycle(DEVICE, SyntheticTransport(200 + index),
                              CATALOGUE, store)
                written[0] += 1
                index += 1
                time.sleep(0.002)
        except Exception as exc:  # pragma: no cover - test failure context
            errors.append(exc)
        finally:
            store.close()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        backup = tmp_path / "live-backup.sqlite"
        metadata = create_backup(database, backup)
    finally:
        stop.set()
        thread.join(5)
    assert not errors
    assert metadata["verification"]["ok"] is True
    report = check_database(backup, full=False, foreign_keys=True)
    assert report["ok"] is True
    connection = sqlite3.connect(backup)
    try:
        # The snapshot contains complete cycles/blocks/measurements only.
        orphans = connection.execute(
            "SELECT COUNT(*) FROM measurements m LEFT JOIN blocks b "
            "ON b.block_id=m.block_id WHERE m.block_id IS NOT NULL AND b.block_id IS NULL"
        ).fetchone()[0]
        assert orphans == 0
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()
    # Source continues to hold at least the snapshot; writer produced new rows.
    store = Store(database)
    try:
        assert store.db.execute(
            "SELECT COUNT(*) FROM cycles").fetchone()[0] >= 2
        assert written[0] > 0
    finally:
        store.close()


def test_check_db_and_backup_restore_cli(tmp_path, capsys):
    from ari_sofar.cli import main
    database = tmp_path / "cli.sqlite"
    _seed(database, cycles=2, aux=False)
    config = tmp_path / "config.toml"
    config.write_text(
        (ROOT / "config.example.toml").read_text().replace(
            'database = "ari-sofar.sqlite"', f'database = "{database}"'))
    assert main(["--config", str(config), "check-db", "--full"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["ok"] is True
    assert checked["schema"]["schema_version"] == 9
    backup = tmp_path / "cli-backup.sqlite"
    assert main(["--config", str(config), "backup", "--output", str(backup)]) == 0
    backed_up = json.loads(capsys.readouterr().out)
    assert backed_up["schema_version"] == 9
    assert backup.is_file()
    restored = tmp_path / "cli-restored.sqlite"
    assert main(["restore", "--source", str(backup),
                 "--destination", str(restored)]) == 0
    restored_report = json.loads(capsys.readouterr().out)
    assert restored_report["schema_version"] == 9
    assert restored.is_file()
    # Existing destination is refused with a concise error and exit 2.
    assert main(["restore", "--source", str(backup),
                 "--destination", str(restored)]) == 2
    assert "refusing to overwrite" in capsys.readouterr().err
    assert main(["--config", str(config), "backup", "--output",
                 str(backup)]) == 2
    assert "refusing to overwrite" in capsys.readouterr().err


def test_backup_restore_and_compaction_reject_source_sidecar_destinations(
        tmp_path):
    from ari_sofar.backup import compact_database
    source = tmp_path / "source.sqlite"
    connection = sqlite3.connect(source)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE synthetic(x INTEGER)")
    connection.execute("INSERT INTO synthetic VALUES (1)")
    connection.commit()
    connection.close()
    for suffix in ("-wal", "-shm", "-journal"):
        destination = Path(str(source) + suffix)
        with pytest.raises(BackupError, match="sidecar"):
            create_backup(source, destination, minimum_reserve_bytes=0,
                          reserve_bytes=0, reserve_fraction=0)
        with pytest.raises(BackupError, match="sidecar"):
            restore_backup(source, destination, minimum_reserve_bytes=0,
                           reserve_bytes=0, reserve_fraction=0)
        with pytest.raises(BackupError, match="sidecar"):
            compact_database(source, destination, minimum_reserve_bytes=0,
                             reserve_bytes=0, reserve_fraction=0)
        assert not destination.exists()
