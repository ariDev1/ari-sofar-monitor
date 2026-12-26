"""Isolated recovery inventory/backup/rehearsal tooling tests.

All fixtures use synthetic temp files/databases under pytest's tmp_path; no
production path, service, serial port, gateway or network is contacted.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

import pytest

from ari_sofar.backup import check_database
from ari_sofar.recovery import (
    RecoveryCapacityError,
    RecoveryError,
    RecoveryValidationError,
    audit_private_permissions,
    create_backup_set,
    estimate_backup_capacity,
    inventory_paths,
    main,
    rehearse_restore_set,
    require_backup_capacity,
    validate_backup_set,
)
from ari_sofar.storage import Store


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _schema_v9_wal_database(path: Path):
    """Create a real schema-v9 WAL database with an uncheckpointed WAL row."""
    store = Store(path)
    try:
        store.db.execute("PRAGMA wal_autocheckpoint=0")
        store.db.execute(
            "CREATE TABLE recovery_test_marker (id INTEGER PRIMARY KEY, value TEXT)")
        store.db.execute(
            "INSERT INTO recovery_test_marker(value) VALUES ('committed-in-wal')")
        store.db.commit()
        wal = Path(str(path) + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0
        yield path, wal
    finally:
        store.close()


def _private_plain_files(root: Path) -> dict[str, Path]:
    config = root / "config.toml"
    config.write_text("private synthetic configuration\n", encoding="utf-8")
    os.chmod(config, 0o600)
    state = root / "acquisition-state.json"
    state.write_text('{"paused": false}\n', encoding="utf-8")
    os.chmod(state, 0o600)
    return {"config": config, "acquisition_state": state}


def test_capacity_refusal_happens_before_destination_creation(tmp_path):
    files = _private_plain_files(tmp_path)
    with _schema_v9_wal_database(tmp_path / "main.sqlite") as (database, wal):
        sources = {"main": database, **files}
        plan = estimate_backup_capacity(
            sources, tmp_path / "new-backup", reserve_bytes=2048,
            working_bytes=128, available_bytes=1024, total_bytes=4096)
        assert plan["sufficient"] is False
        assert plan["shortfall_bytes"] > 0
        assert plan["required_bytes"] == (
            plan["total_output_bytes"] + 128 + 2048)
        assert plan["total_output_bytes"] > database.stat().st_size + wal.stat().st_size
        assert plan["independent_filesystem"] is False

        attempts = {
            "require": lambda: require_backup_capacity(
                sources, tmp_path / "new-backup", reserve_bytes=2048,
                working_bytes=128, available_bytes=1024, total_bytes=4096),
            "create": lambda: create_backup_set(
                sources, tmp_path / "new-backup", reserve_bytes=2048,
                working_bytes=128, available_bytes=1024, total_bytes=4096),
        }
        for operation in attempts.values():
            with pytest.raises(RecoveryCapacityError, match="Insufficient destination space"):
                operation()
        assert not (tmp_path / "new-backup").exists()
        assert not list(tmp_path.glob(".new-backup*"))

        enough = estimate_backup_capacity(
            sources, tmp_path / "new-backup", reserve_bytes=2048,
            working_bytes=128, available_bytes=plan["required_bytes"],
            total_bytes=4096)
        assert enough["sufficient"] is True
        assert enough["shortfall_bytes"] == 0


def test_wal_aware_backup_set_validate_and_rehearsal_no_source_mutation(tmp_path):
    files = _private_plain_files(tmp_path)
    with _schema_v9_wal_database(tmp_path / "main.sqlite") as (database, wal):
        sources = {"main": database, **files}
        source_names_before = {p.name for p in tmp_path.iterdir()}
        main_before = (database.stat().st_size, database.stat().st_mtime_ns,
                       _sha256(database))
        wal_before = (wal.stat().st_size, wal.stat().st_mtime_ns, _sha256(wal))

        manifest = create_backup_set(
            sources, tmp_path / "backup-set", full_check=True,
            reserve_bytes=0, declare_complete_scope=True)
        manifest_path = Path(manifest["manifest_path"])
        backup_dir = tmp_path / "backup-set"
        assert manifest_path.is_file()
        assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
        assert manifest["format"] == "ari-sofar-recovery-manifest/1"
        assert manifest["scope"]["complete"] is True
        assert manifest["scope"]["required_roles"] == sorted(sources)
        for key in ("application_version", "deployment_revision",
                    "deployment_id", "dependency_fingerprint",
                    "venv_fingerprint", "sqlite_version"):
            assert key in manifest["provenance"]
        metadata_doc = json.loads(
            (backup_dir / "main.sqlite.backup.json").read_text())
        assert metadata_doc["application_version"] == \
            manifest["provenance"]["application_version"]
        assert metadata_doc["venv_fingerprint"]
        assert {entry["role"] for entry in manifest["entries"]} == set(sources)
        for entry in manifest["entries"]:
            backup_file = backup_dir / entry["backup_file"]
            assert backup_file.is_file()
            assert stat.S_IMODE(backup_file.stat().st_mode) == 0o600
        sqlite_entry = next(
            entry for entry in manifest["entries"] if entry["role"] == "main")
        assert sqlite_entry["kind"] == "sqlite"
        assert sqlite_entry["schema_version"] == 9
        assert sqlite_entry["verification_ok"] is True

        # Source main DB and WAL are untouched and still present.
        assert (database.stat().st_size, database.stat().st_mtime_ns,
                _sha256(database)) == main_before
        assert (wal.stat().st_size, wal.stat().st_mtime_ns,
                _sha256(wal)) == wal_before
        assert not (wal.with_name(wal.name + "-journal")).exists()
        assert {p.name for p in tmp_path.iterdir()} - {"backup-set"} == source_names_before

        validation = validate_backup_set(
            manifest_path, required_roles={"main", "config", "acquisition_state"})
        assert validation["ok"] is True
        assert validation["missing_roles"] == []
        missing = validate_backup_set(
            manifest_path, required_roles={"main", "config", "audit"})
        assert missing["ok"] is False
        assert missing["missing_roles"] == ["audit"]
        assert "audit:missing_from_manifest" in missing["errors"]

        backup_hashes_before = {
            entry["role"]: _sha256(backup_dir / entry["backup_file"])
            for entry in manifest["entries"]
        }
        rehearsal = rehearse_restore_set(
            manifest_path, tmp_path / "restore-rehearsal",
            full_check=True, reserve_bytes=0)
        assert rehearsal["ok"] is True
        assert rehearsal["report_path"] and Path(rehearsal["report_path"]).is_file()
        assert stat.S_IMODE(Path(rehearsal["report_path"]).stat().st_mode) == 0o600
        by_role = {entry["role"]: entry for entry in rehearsal["entries"]}
        assert by_role["main"]["ok"] is True
        assert by_role["main"]["schema_version"] == 9
        restored_db = tmp_path / "restore-rehearsal" / "main.sqlite"
        assert stat.S_IMODE(restored_db.stat().st_mode) == 0o600
        assert check_database(restored_db, full=True)["ok"] is True
        connection = sqlite3.connect(
            restored_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            value = connection.execute(
                "SELECT value FROM recovery_test_marker").fetchone()[0]
        finally:
            connection.close()
        assert value == "committed-in-wal"
        assert (tmp_path / "restore-rehearsal" / "config.toml").read_text(
            encoding="utf-8") == files["config"].read_text(encoding="utf-8")
        assert by_role["config"]["byte_identical_to_backup"] is True
        assert by_role["acquisition_state"]["byte_identical_to_backup"] is True

        # Backup files remain unchanged by validation/rehearsal.
        assert {
            entry["role"]: _sha256(backup_dir / entry["backup_file"])
            for entry in manifest["entries"]
        } == backup_hashes_before
        assert (database.stat().st_size, database.stat().st_mtime_ns,
                _sha256(database)) == main_before
        assert (wal.stat().st_size, wal.stat().st_mtime_ns,
                _sha256(wal)) == wal_before

        # Restore never overwrites an existing destination.
        existing = tmp_path / "existing-destination"
        existing.mkdir()
        (existing / "keep.txt").write_text("keep", encoding="utf-8")
        with pytest.raises(RecoveryError, match="use a new directory"):
            rehearse_restore_set(manifest_path, existing, reserve_bytes=0)
        assert (existing / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_validation_detects_unsafe_modes_and_corrupt_backup_hash(tmp_path):
    files = _private_plain_files(tmp_path)
    with _schema_v9_wal_database(tmp_path / "main.sqlite") as (database, _wal):
        manifest = create_backup_set(
            {"main": database, "config": files["config"]},
            tmp_path / "backup-set", full_check=False, reserve_bytes=0,
            declare_complete_scope=True)
        manifest_path = Path(manifest["manifest_path"])
        backup_dir = tmp_path / "backup-set"
        main_backup = backup_dir / "main.sqlite"

        os.chmod(main_backup, 0o644)
        unsafe = validate_backup_set(manifest_path)
        assert unsafe["ok"] is False
        assert any("backup_mode_not_private" in error for error in unsafe["errors"])

        os.chmod(main_backup, 0o600)
        assert validate_backup_set(manifest_path)["ok"] is True

        with main_backup.open("ab") as handle:
            handle.write(b"corruption")
        corrupt = validate_backup_set(manifest_path)
        assert corrupt["ok"] is False
        assert any("size_mismatch" in error or "sha256_mismatch" in error
                   for error in corrupt["errors"])
        with pytest.raises(RecoveryValidationError, match="validation failed"):
            rehearse_restore_set(manifest_path, tmp_path / "would-restore",
                                 reserve_bytes=0)
        assert not (tmp_path / "would-restore").exists()


def test_inventory_and_permission_checks_are_read_only(tmp_path):
    database = tmp_path / "plain.sqlite"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO items(value) VALUES ('a'), ('b')")
        connection.commit()
    finally:
        connection.close()
    os.chmod(database, 0o644)
    config = tmp_path / "config.toml"
    config.write_text("synthetic\n", encoding="utf-8")
    os.chmod(config, 0o600)

    before = {p.name for p in tmp_path.iterdir()}
    inventory = inventory_paths({"db": database, "config": config})
    assert inventory["read_only"] is True
    assert inventory["summary"]["item_count"] == 2
    assert inventory["summary"]["missing_count"] == 0
    by_role = {entry["role"]: entry for entry in inventory["items"]}
    sqlite_meta = by_role["db"]["sqlite"]
    assert sqlite_meta["metadata_source"] == "main_file_immutable_read_only_ignores_wal"
    assert sqlite_meta["page_size"] > 0
    assert sqlite_meta["page_count"] >= 1
    assert sqlite_meta["freelist_pages"] >= 0
    assert sqlite_meta["wal"]["exists"] is False
    assert sqlite_meta["shm"]["exists"] is False
    assert {p.name for p in tmp_path.iterdir()} == before
    unsafe_roles = {item["role"] for item in inventory["unsafe_private_modes"]}
    assert "db" in unsafe_roles and "config" not in unsafe_roles

    private_dir = tmp_path / "private"
    private_dir.mkdir()
    os.chmod(private_dir, 0o700)
    private_file = private_dir / "token"
    private_file.write_text("placeholder\n", encoding="utf-8")
    os.chmod(private_file, 0o600)
    loose_file = private_dir / "loose"
    loose_file.write_text("loose\n", encoding="utf-8")
    os.chmod(loose_file, 0o664)
    loose_dir = private_dir / "loose-dir"
    loose_dir.mkdir()
    os.chmod(loose_dir, 0o755)

    ok_report = audit_private_permissions(
        {"dir": private_dir, "token": private_file})
    assert ok_report["ok"] is True
    bad_report = audit_private_permissions(
        {"dir": private_dir, "token": private_file,
         "loose": loose_file, "loose_dir": loose_dir})
    assert bad_report["ok"] is False
    assert {v["role"] for v in bad_report["violations"]} == {"loose", "loose_dir"}
    missing_report = audit_private_permissions({"missing": tmp_path / "absent"})
    assert missing_report["ok"] is False
    assert missing_report["missing"] == ["missing"]
    allowed_missing = audit_private_permissions(
        {"missing": tmp_path / "absent"}, require_existing=False)
    assert allowed_missing["ok"] is True


def test_cli_inventory_and_capacity_refusal(tmp_path, capsys):
    database = tmp_path / "plain.sqlite"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()
    os.chmod(database, 0o600)

    assert main(["inventory", "--item", f"db={database}"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["format"] == "ari-sofar-recovery-inventory/1"
    assert output["summary"]["item_count"] == 1

    destination = tmp_path / "cli-backup"
    assert main([
        "capacity", "--destination", str(destination),
        "--source", f"db={database}", "--reserve-bytes", "0",
        "--available-bytes", "0",
    ]) == 2
    capacity = json.loads(capsys.readouterr().out)
    assert capacity["sufficient"] is False
    assert capacity["shortfall_bytes"] > 0
    assert not destination.exists()


def test_incomplete_manifest_requires_explicit_complete_profile(tmp_path):
    files = _private_plain_files(tmp_path)
    with _schema_v9_wal_database(tmp_path / "main.sqlite") as (database, _wal):
        manifest = create_backup_set(
            {"main": database, **files}, tmp_path / "incomplete-backup",
            reserve_bytes=0)
        manifest_path = Path(manifest["manifest_path"])
        assert manifest["scope"]["complete"] is False
        report = validate_backup_set(manifest_path)
        assert report["ok"] is False
        assert "manifest_scope_not_complete" in report["errors"]
        with pytest.raises(RecoveryValidationError,
                           match="validation failed"):
            rehearse_restore_set(manifest_path,
                                 tmp_path / "would-restore",
                                 reserve_bytes=0)
        # Explicit allow-incomplete is available only for deliberate subset
        # inspection, never for a complete recovery claim.
        allowed = validate_backup_set(
            manifest_path, require_complete=False)
        assert allowed["ok"] is True
        assert allowed["scope"]["complete"] is False

        # A production profile refuses incomplete sources before creating
        # destination files.
        with pytest.raises(RecoveryError,
                           match="Required recovery role"):
            create_backup_set(
                {"measurement_db": database},
                tmp_path / "profile-refusal",
                profile="workstation_viewer",
                reserve_bytes=0)
        assert not (tmp_path / "profile-refusal").exists()


def test_rehearsal_refuses_filesystem_without_hard_links(tmp_path, monkeypatch):
    files = _private_plain_files(tmp_path)
    with _schema_v9_wal_database(tmp_path / "main.sqlite") as (database, _wal):
        manifest = create_backup_set(
            {"main": database, **files}, tmp_path / "backup-set",
            reserve_bytes=0, declare_complete_scope=True)
        manifest_path = Path(manifest["manifest_path"])

        def no_link(*args, **kwargs):
            raise OSError("hard links unsupported")
        monkeypatch.setattr(os, "link", no_link)
        with pytest.raises(RecoveryError,
                           match="hard links unsupported|no-overwrite hard"):
            rehearse_restore_set(manifest_path, tmp_path / "no-link-restore",
                                 reserve_bytes=0)
        assert not (tmp_path / "no-link-restore" / "config.toml").exists()
