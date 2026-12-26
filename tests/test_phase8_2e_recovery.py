"""Phase 8.2E WP-09/DEP-05 isolated synthetic recovery tests.

All stores, backups, journals and restore destinations are synthetic files
under pytest ``tmp_path``. No production configuration/database/service,
hardware, serial port, network/gateway request or real backup/restore is used.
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

from ari_sofar.backup import (
    BackupError, check_database, create_backup, restore_backup,
)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.system_log import SystemLogStore
from ari_sofar.chint.store import MeterStore
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.local_acquisition.pcu_audit import PcuSelectorAuditJournal
from ari_sofar.local_acquisition.pcu_dual import (
    PcuDualRestorationJournal, PcuDualTrialLedger,
)
from ari_sofar.local_acquisition.ram_first import SummaryStore
from ari_sofar.local_acquisition.recorder import LocalAcquisitionRecorder
from ari_sofar.recovery import (
    RecoveryCapacityError, RecoveryError, RecoveryValidationError,
    create_backup_set, main, profile_required_roles, rehearse_restore_set,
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


def _snapshot_tree(root: Path) -> dict[str, tuple[str, str, int, str | None]]:
    snapshot: dict[str, tuple[str, str, int, str | None]] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs.sort()
        files.sort()
        for name in dirs:
            path = current_path / name
            rel = path.relative_to(root).as_posix()
            info = path.lstat()
            assert not stat.S_ISLNK(info.st_mode)
            snapshot[rel + "/"] = (
                "dir", f"{stat.S_IMODE(info.st_mode):04o}", 0, None)
        for name in files:
            path = current_path / name
            rel = path.relative_to(root).as_posix()
            info = path.lstat()
            assert not stat.S_ISLNK(info.st_mode)
            snapshot[rel] = (
                "file", f"{stat.S_IMODE(info.st_mode):04o}",
                int(info.st_size), _sha256(path))
    return snapshot


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _write_private(path: Path, content: str | bytes) -> Path:
    _private_dir(path.parent)
    data = content.encode("utf-8") if isinstance(content, str) else content
    descriptor = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(path, 0o600)
    return path


@contextmanager
def _wal_measurement_db(path: Path):
    store = Store(path)
    try:
        store.db.execute("PRAGMA wal_autocheckpoint=0")
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS phase82e_marker("
            "id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        store.db.execute(
            "INSERT INTO phase82e_marker(value) VALUES ('committed-in-wal')")
        store.db.commit()
        wal = Path(str(path) + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0
        os.chmod(path, 0o600)
        yield path, wal
    finally:
        store.close()


def _make_control_audit_db(path: Path) -> Path:
    store = ControlAuditStore(path)
    try:
        session_id = store.begin_session(
            device_id="synthetic", firmware="V120005",
            operator="synthetic", started_at="2026-12-26T10:00:00+00:00")
        store.record_event(session_id, "synthetic_control_event",
                           {"summary": "synthetic control", "value": 1})
        store.record_physical_event(
            session_id, "synthetic_physical_event",
            {"summary": "synthetic physical audit", "physical_transmission": False})
        store.record_physical_command(
            session_id,
            command={"command_id": "cmd-1", "command_type": "synthetic",
                     "device_id": "synthetic", "firmware": "V120005",
                     "payload": {"placeholder": True}},
            validation_result={"ok": True},
            transmission_result={"ok": True},
            readback={"match": True},
            physical_transmission=False)
        store.finish_session(session_id, status="completed",
                             finished_at="2026-12-26T10:01:00+00:00")
    finally:
        store.close()
    os.chmod(path, 0o600)
    return path


def _make_ems_db(path: Path) -> Path:
    store = EmsResearchStore(path)
    try:
        store.db.execute(
            "INSERT INTO ems_sessions(session_id,kind,mode,started_at,"
            "status,source_label,config_json) VALUES(?,?,?,?,?,?,?)",
            ("sess-1", "shadow", "shadow", "2026-12-26T10:00:00+00:00",
             "completed", "synthetic", "{}"))
        store.db.commit()
    finally:
        store.close()
    os.chmod(path, 0o600)
    return path


def _make_system_log_db(path: Path) -> Path:
    store = SystemLogStore(path)
    try:
        store.append_event({
            "event_type": "synthetic_event", "message": "synthetic system log",
            "category": "system", "severity": "INFO",
            "timestamp_utc": "2026-12-26T10:00:00+00:00",
            "device_id": "synthetic", "source": "synthetic",
        })
    finally:
        store.close()
    os.chmod(path, 0o600)
    return path


def _make_selector_audit(path: Path, *, source: str = "pcu_dual") -> Path:
    journal = PcuSelectorAuditJournal(path)
    journal.append(source=source, event="selector_write_reserved",
                   transaction_id="tx-1", action="select_pcu2", selector=2,
                   outcome="reserved_before_transmission",
                   restoration_required=True, restoration_verified=False)
    journal.append(source=source, event="selector_write_result",
                   transaction_id="tx-1", action="select_pcu2", selector=2,
                   outcome="write_verified", write_acknowledged=True,
                   outcome_unknown=False, definitely_not_transmitted=False,
                   serial_write_attempted=True, readback_raw_words=[2],
                   readback_match=True, restoration_required=True,
                   restoration_verified=False)
    os.chmod(path, 0o600)
    return path


def _capture_document(capture: dict) -> bytes:
    payload = dict(capture)
    payload["capture_sha256"] = hashlib.sha256(json.dumps(
        capture, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")).hexdigest()
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _source_assets(root: Path) -> tuple[dict[str, Path], dict[str, object]]:
    """Create a complete workstation profile source set plus extra evidence."""
    sources: dict[str, Path] = {}
    root = _private_dir(root)
    sources["measurement_db"] = root / "measurement.sqlite"
    sources["ems_research_db"] = _make_ems_db(root / "ems.sqlite")
    sources["control_audit_db"] = _make_control_audit_db(
        root / "control-audit.sqlite")
    sources["system_log_db"] = _make_system_log_db(root / "system-log.sqlite")

    for role in (
            "config", "ems_config", "acquisition_state", "retention_state",
            "runtime_manifest", "tokens", "ssh_config",
            "deployment_active_metadata", "deployment_previous_metadata"):
        sources[role] = _write_private(
            root / f"{role}.txt", f"synthetic {role}\n")

    sources["restoration_attempt"] = _write_private(
        root / "restoration-attempt.json", json.dumps({
            "contract": "ari_restoration_recovery_attempt_v1",
            "session_id": "session-1", "device_id": "synthetic",
            "capture_sha256": "a" * 64, "status": "started",
            "physical_transmission": False,
        }, sort_keys=True) + "\n")
    sources["restoration_attempt_events"] = _write_private(
        root / "restoration-attempt.json.events.jsonl",
        json.dumps({"event": "recovery_started",
                    "at": "2026-12-26T10:00:00+00:00"}, sort_keys=True) + "\n")
    capture = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-1", "audit_session_id": "audit-1",
        "device_id": "synthetic",
        "restoration_obligations": ["operating_mode", "passive_schedule"],
        "original_values": {"energy_storage_mode": 0, "gdes_w": 0},
    }
    sources["unresolved_session_recovery"] = _write_private(
        root / "unresolved-session-recovery.json",
        _capture_document(capture))

    directory_roles = (
        "control_recovery_snapshots", "control_profiles",
        "authorization_templates", "authorization_records", "catalogues",
        "deployment_manifests", "systemd_user_units",
    )
    for role in directory_roles:
        directory = _private_dir(root / role)
        nested = _private_dir(directory / "nested")
        _write_private(nested / "member.txt", f"directory member {role}\n")
        _write_private(directory / "root-member.bin", b"\x00\x01\x02private")
        sources[role] = directory
    # Recognized restoration capture inside the snapshot directory.
    snapshots_dir = sources["control_recovery_snapshots"]
    _write_private(snapshots_dir / "snapshot-1.json", _capture_document({
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-2", "audit_session_id": "audit-2",
        "device_id": "synthetic",
        "restoration_obligations": ["operating_mode"],
    }))

    # Extra per-host evidence roles used by the complete backup round-trip.
    sources["pcu_dual_selector_audit"] = _make_selector_audit(
        root / "pcu-dual-selector-audit.jsonl", source="pcu_dual")
    sources["pcu_commissioning_selector_audit"] = _make_selector_audit(
        root / "pcu-commissioning-selector-audit.jsonl",
        source="pcu_commissioning")
    journal = PcuDualRestorationJournal(root / "pcu-dual-restoration.json")
    journal.begin(transaction_id="tx-dual-1",
                  original_identity_raw_words=[1, 2, 3])
    sources["pcu_dual_restoration_journal"] = root / "pcu-dual-restoration.json"
    trial = PcuDualTrialLedger(root / "pcu-dual-trial.json")
    trial.save({
        "status": "pending_readiness", "started_at": None, "expires_at": None,
        "trial_duration_s": 0.0, "max_selector_transactions": 1,
        "max_selector_writes": 2, "transactions_started": 0,
        "transactions_completed": 0, "physical_selector_writes": 0,
        "acknowledged_writes": 0, "restoration_reserved": False,
        "stopped_reason": None, "last_error": None,
    })
    sources["pcu_dual_trial_ledger"] = root / "pcu-dual-trial.json"
    sources["pcu_last_verified"] = _write_private(
        root / "pcu-investigation-last-verified.json",
        json.dumps({
            "schema": "ari_sofar_pcu_last_verified_v1",
            "device_id": "synthetic", "persisted_at":
                "2026-12-26T10:00:00+00:00",
            "result": {"outcome": "ok"},
            "result_sha256": hashlib.sha256(json.dumps(
                {"outcome": "ok"}, sort_keys=True, separators=(",", ":"),
                ensure_ascii=True).encode("utf-8")).hexdigest(),
        }, sort_keys=True) + "\n")
    # Fill the last-verified record checksum.
    last_verified_path = sources["pcu_last_verified"]
    last_verified = json.loads(last_verified_path.read_text())
    last_verified["record_sha256"] = hashlib.sha256(json.dumps(
        last_verified, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")).hexdigest()
    _write_private(last_verified_path,
                   json.dumps(last_verified, sort_keys=True) + "\n")
    sources["local_acquisition_ownership"] = _write_private(
        root / "ownership.json", json.dumps({
            "mode": "local_acquisition", "owner_id": "synthetic-owner",
            "expires_at": "2099-01-01T00:00:00+00:00",
        }, sort_keys=True) + "\n")
    sources["misc_store"] = root / "generic.sqlite"
    connection = sqlite3.connect(sources["misc_store"])
    try:
        connection.execute(
            "CREATE TABLE synthetic_kv(key TEXT PRIMARY KEY, value TEXT)")
        connection.execute(
            "INSERT INTO synthetic_kv(key,value) VALUES('k','v')")
        connection.commit()
    finally:
        connection.close()
    os.chmod(sources["misc_store"], 0o600)
    return sources, {"capture": capture, "generic_store_kind": "generic"}


def test_profile_required_roles_declare_complete_phase8_2e_roles():
    workstation = set(profile_required_roles("workstation_viewer"))
    assert {
        "restoration_attempt", "restoration_attempt_events",
        "unresolved_session_recovery", "authorization_templates",
        "authorization_records", "catalogues", "deployment_manifests",
        "deployment_active_metadata", "deployment_previous_metadata",
        "control_recovery_snapshots", "control_profiles",
    } <= workstation
    omarchy = set(profile_required_roles("omarchy_control"))
    assert {
        "pcu_dual_selector_audit", "pcu_commissioning_selector_audit",
        "pcu_last_verified", "local_acquisition_ownership",
        "pcu_commissioning_restoration_journal",
        "pcu_commissioning_authorization", "local_acquisition_authorization",
    } <= omarchy


def test_multi_store_profile_backup_validate_rehearsal_round_trip(tmp_path):
    sources_root = tmp_path / "sources"
    sources, extras = _source_assets(sources_root)
    backup_destination = tmp_path / "backup-set"
    restore_destination = tmp_path / "restore-rehearsal"

    with _wal_measurement_db(sources["measurement_db"]) as (measurement, wal):
        sources_before = _snapshot_tree(sources_root)
        measurement_before = (
            measurement.stat().st_size, measurement.stat().st_mtime_ns,
            _sha256(measurement))
        wal_before = (wal.stat().st_size, wal.stat().st_mtime_ns, _sha256(wal))

        manifest = create_backup_set(
            sources, backup_destination, full_check=True, reserve_bytes=0,
            profile="workstation_viewer",
            store_kinds={"misc_store": extras["generic_store_kind"]})
        manifest_path = Path(manifest["manifest_path"])
        assert manifest["scope"]["complete"] is True
        assert manifest["scope"]["profile"] == "workstation_viewer"
        assert set(profile_required_roles("workstation_viewer")) <= {
            entry["role"] for entry in manifest["entries"]}
        assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(backup_destination.stat().st_mode) == 0o700

        entries_by_role = {
            entry["role"]: entry for entry in manifest["entries"]}
        assert entries_by_role["measurement_db"]["store_kind"] == "measurement"
        assert entries_by_role["measurement_db"]["schema_version"] == 9
        assert entries_by_role["measurement_db"]["version"] == 9
        assert entries_by_role["system_log_db"]["store_kind"] == "system_log"
        assert entries_by_role["control_audit_db"]["store_kind"] == "control_audit"
        assert entries_by_role["ems_research_db"]["store_kind"] == "ems_research"
        assert entries_by_role["misc_store"]["store_kind"] == "generic"
        assert entries_by_role["control_recovery_snapshots"]["kind"] == "directory"
        assert entries_by_role["control_recovery_snapshots"]["member_count"] >= 2
        assert entries_by_role["control_recovery_snapshots"]["members"]
        for entry in manifest["entries"]:
            backup_path = backup_destination / entry["backup_file"]
            if entry["kind"] == "directory":
                assert backup_path.is_dir()
                assert stat.S_IMODE(backup_path.stat().st_mode) == 0o700
            else:
                assert backup_path.is_file()
                assert stat.S_IMODE(backup_path.stat().st_mode) == 0o600

        # Metadata carries the generic store kind/version as well.
        generic_metadata = json.loads(
            (backup_destination / "misc_store.sqlite.backup.json").read_text())
        assert generic_metadata["store_kind"] == "generic"
        assert generic_metadata["store_version"] is None

        validation = validate_backup_set(
            manifest_path, profile="workstation_viewer",
            run_database_checks=True, full_check=True,
            run_audit_checks=True)
        assert validation["ok"] is True, validation["errors"]
        assert validation["missing_roles"] == []
        assert validation["errors"] == []
        validation_entries = {
            entry["role"]: entry for entry in validation["entries"]}
        assert validation_entries["control_audit_db"][
            "control_audit_chains"]["ok"] is True
        assert validation_entries["control_audit_db"][
            "control_audit_chains"]["session_count"] == 1
        for role in ("pcu_dual_selector_audit",
                     "pcu_commissioning_selector_audit"):
            selector = validation_entries[role]["restoration_artifact"]
            assert selector["kind"] == "pcu_selector_audit"
            assert selector["ok"] is True
            assert selector["sequence"] == 2
            assert isinstance(selector["last_hash"], str)
            assert len(selector["last_hash"]) == 64
            assert "recovery_report" in selector
        assert any(
            item["role"] == "pcu_dual_selector_audit"
            for item in validation["audit_chain_checks"])
        obligations = {
            item["role"]: item["obligation"]
            for item in validation["restoration_obligations"]}
        assert obligations["pcu_dual_restoration_journal"][
            "restoration_required"] is True
        assert obligations["pcu_dual_restoration_journal"][
            "preserved_obligation"] is True
        assert obligations["unresolved_session_recovery"][
            "preserved_obligations"] == ["operating_mode", "passive_schedule"]

        backup_hashes_before = {
            entry["role"]: (
                _snapshot_tree(backup_destination / entry["backup_file"])
                if entry["kind"] == "directory" else
                _sha256(backup_destination / entry["backup_file"]))
            for entry in manifest["entries"]
        }
        manifest_before = _sha256(manifest_path)

        rehearsal = rehearse_restore_set(
            manifest_path, restore_destination, full_check=True,
            profile="workstation_viewer", reserve_bytes=0)
        assert rehearsal["ok"] is True, rehearsal["errors"]
        assert rehearsal["validation_ok"] is True
        assert rehearsal["errors"] == []
        report_path = Path(rehearsal["report_path"])
        assert report_path.is_file()
        assert stat.S_IMODE(report_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(restore_destination.stat().st_mode) == 0o700

        restored_by_role = {
            entry["role"]: entry for entry in rehearsal["entries"]}
        restored_main = restore_destination / "measurement_db.sqlite"
        assert stat.S_IMODE(restored_main.stat().st_mode) == 0o600
        assert check_database(restored_main, full=True)["ok"] is True
        connection = sqlite3.connect(
            restored_main.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            marker = connection.execute(
                "SELECT value FROM phase82e_marker").fetchone()[0]
        finally:
            connection.close()
        assert marker == "committed-in-wal"
        assert restored_by_role["measurement_db"]["verification_ok"] is True
        assert restored_by_role["measurement_db"]["store_kind"] == "measurement"
        assert restored_by_role["control_audit_db"][
            "control_audit_chains"]["ok"] is True
        assert restored_by_role["misc_store"]["store_kind"] == "generic"

        restored_snapshots = restore_destination / "control_recovery_snapshots"
        assert stat.S_IMODE(restored_snapshots.stat().st_mode) == 0o700
        restored_nested = restored_snapshots / "nested"
        assert stat.S_IMODE(restored_nested.stat().st_mode) == 0o700
        assert stat.S_IMODE(
            (restored_snapshots / "root-member.bin").stat().st_mode) == 0o600
        directory_report = restored_by_role["control_recovery_snapshots"]
        assert directory_report["kind"] == "directory"
        assert directory_report["ok"] is True
        assert directory_report["members_ok"] is True
        assert directory_report["byte_identical_to_backup"] is True
        assert all(member["ok"] for member in directory_report["members"])
        assert _snapshot_tree(restored_snapshots) == _snapshot_tree(
            backup_destination / "control_recovery_snapshots")

        # Restored selector audit chain and restoration obligations match.
        restored_selector_path = (
            restore_destination /
            restored_by_role["pcu_dual_selector_audit"]["restored_file"])
        restored_journal = PcuSelectorAuditJournal(restored_selector_path)
        assert restored_journal.verify()["ok"] is True
        assert restored_journal.sequence == 2
        assert restored_journal.last_hash == (
            validation_entries["pcu_dual_selector_audit"]
            ["restoration_artifact"]["last_hash"])
        restored_obligations = {
            item["role"]: item["obligation"]
            for item in rehearsal["restoration_obligations"]}
        assert restored_obligations["pcu_dual_restoration_journal"] == (
            obligations["pcu_dual_restoration_journal"])
        assert restored_obligations["unresolved_session_recovery"] == (
            obligations["unresolved_session_recovery"])
        loaded_journal = PcuDualRestorationJournal(
            restore_destination /
            restored_by_role["pcu_dual_restoration_journal"]["restored_file"]
        ).load()
        assert loaded_journal["restoration_required"] is True
        assert loaded_journal["transaction_id"] == "tx-dual-1"

        # Source assets, backup copies and manifest never mutated. The live
        # SQLite -shm lock file may update read/lock metadata during read-only
        # inspection (documented), while main/WAL bytes/modes are unchanged.
        sources_after = _snapshot_tree(sources_root)
        expected_sources = {
            key: value for key, value in sources_before.items()
            if not key.endswith("-shm")}
        actual_sources = {
            key: value for key, value in sources_after.items()
            if not key.endswith("-shm")}
        assert actual_sources == expected_sources
        assert (sources_root / "measurement.sqlite-shm").exists()
        assert (measurement.stat().st_size, measurement.stat().st_mtime_ns,
                _sha256(measurement)) == measurement_before
        assert (wal.stat().st_size, wal.stat().st_mtime_ns,
                _sha256(wal)) == wal_before
        assert _sha256(manifest_path) == manifest_before
        assert {
            entry["role"]: (
                _snapshot_tree(backup_destination / entry["backup_file"])
                if entry["kind"] == "directory" else
                _sha256(backup_destination / entry["backup_file"]))
            for entry in manifest["entries"]
        } == backup_hashes_before

    # No destination overwrite for either backup or rehearsal.
    with pytest.raises(RecoveryError, match="Destination already exists|use a new"):
        create_backup_set(
            sources, backup_destination, reserve_bytes=0,
            profile="workstation_viewer",
            store_kinds={"misc_store": extras["generic_store_kind"]})
    existing = tmp_path / "existing"
    existing.mkdir()
    os.chmod(existing, 0o700)
    keep = _write_private(existing / "keep.txt", "keep\n")
    with pytest.raises(RecoveryError, match="use a new directory"):
        rehearse_restore_set(
            manifest_path, existing, reserve_bytes=0,
            profile="workstation_viewer")
    assert keep.read_text(encoding="utf-8") == "keep\n"


def test_capacity_refusal_and_missing_profile_roles_happen_before_files(tmp_path):
    source_root = _private_dir(tmp_path / "sources")
    snapshots = _private_dir(source_root / "snapshots")
    _write_private(snapshots / "member.txt", "x" * 2048)
    config = _write_private(source_root / "config.toml", "synthetic\n")
    destination = tmp_path / "low-space-backup"
    sources = {"snapshots": snapshots, "config": config}

    with pytest.raises(RecoveryCapacityError, match="Insufficient destination space"):
        create_backup_set(
            sources, destination, reserve_bytes=0, available_bytes=1,
            total_bytes=4096)
    assert not destination.exists()
    assert not list(tmp_path.glob(".low-space-backup*"))

    with pytest.raises(RecoveryError, match="Required recovery role"):
        create_backup_set(
            sources, destination, profile="omarchy_control", reserve_bytes=0)
    assert not destination.exists()
    with pytest.raises(RecoveryError, match="pcu_commissioning_selector_audit"):
        create_backup_set(
            {"pcu_dual_selector_audit": config},
            destination, profile="omarchy_control", reserve_bytes=0)
    assert not destination.exists()


def test_symlink_and_unsafe_directory_assets_are_refused(tmp_path):
    source_root = _private_dir(tmp_path / "sources")
    directory = _private_dir(source_root / "tree")
    _write_private(directory / "ok.txt", "ok\n")
    os.symlink("/etc/passwd", directory / "link")
    destination = tmp_path / "symlink-backup"
    with pytest.raises(RecoveryError, match="Symlink|symlink"):
        create_backup_set(
            {"tree": directory}, destination, reserve_bytes=0)
    assert not destination.exists()

    link_asset = tmp_path / "asset-link"
    os.symlink(directory / "ok.txt", link_asset)
    with pytest.raises(RecoveryError, match="symlink"):
        create_backup_set(
            {"tree": link_asset}, tmp_path / "asset-link-backup",
            reserve_bytes=0)
    assert not (tmp_path / "asset-link-backup").exists()


def test_corruption_detection_for_backup_hash_audit_chain_selector_and_directory(
        tmp_path):
    root = _private_dir(tmp_path / "sources")
    config = _write_private(root / "config.toml", "synthetic private\n")
    control_audit = _make_control_audit_db(root / "control-audit.sqlite")

    # Same-size tamper of a plain backup file is detected by hash.
    manifest = create_backup_set(
        {"config": config}, tmp_path / "file-backup", reserve_bytes=0,
        declare_complete_scope=True)
    manifest_path = Path(manifest["manifest_path"])
    backup_config = tmp_path / "file-backup" / "config.toml"
    backup_config.write_text("tampered private\n", encoding="utf-8")
    os.chmod(backup_config, 0o600)
    report = validate_backup_set(manifest_path)
    assert report["ok"] is False
    assert any("sha256_mismatch" in error for error in report["errors"])
    with pytest.raises(RecoveryValidationError, match="validation failed"):
        rehearse_restore_set(
            manifest_path, tmp_path / "file-restore", reserve_bytes=0)
    assert not (tmp_path / "file-restore").exists()

    # Break the control-audit hash chain while keeping structural/FK integrity.
    connection = sqlite3.connect(control_audit)
    try:
        connection.execute(
            "UPDATE control_audit_events SET entry_hash=? WHERE event_id=1",
            ("0" * 64,))
        connection.commit()
    finally:
        connection.close()
    audit_set = create_backup_set(
        {"control_audit_db": control_audit}, tmp_path / "audit-backup",
        required_roles=["control_audit_db"], reserve_bytes=0)
    audit_manifest = Path(audit_set["manifest_path"])
    audit_validation = validate_backup_set(
        audit_manifest, required_roles=["control_audit_db"],
        run_database_checks=True, full_check=True, run_audit_checks=True)
    assert audit_validation["ok"] is False
    assert any(
        "control_audit_chain_check_failed" in error
        for error in audit_validation["errors"])
    assert audit_validation["audit_chain_checks"][0]["ok"] is False
    with pytest.raises(RecoveryValidationError, match="validation failed"):
        rehearse_restore_set(
            audit_manifest, tmp_path / "audit-restore", reserve_bytes=0,
            required_roles=["control_audit_db"])
    assert not (tmp_path / "audit-restore").exists()

    # Corrupt/truncated selector audit JSONL chain is detected.
    selector = _make_selector_audit(root / "selector.jsonl")
    with selector.open("ab") as handle:
        handle.write(b'{"contract":"truncated')
    selector_set = create_backup_set(
        {"pcu_dual_selector_audit": selector}, tmp_path / "selector-backup",
        required_roles=["pcu_dual_selector_audit"], reserve_bytes=0)
    selector_manifest = Path(selector_set["manifest_path"])
    selector_validation = validate_backup_set(
        selector_manifest, required_roles=["pcu_dual_selector_audit"],
        run_database_checks=True, full_check=True, run_audit_checks=True)
    assert selector_validation["ok"] is False
    assert any(
        "restoration_artifact_check_failed" in error
        for error in selector_validation["errors"])
    selector_item = selector_validation["entries"][0]["restoration_artifact"]
    assert selector_item["ok"] is False
    assert selector_item["truncated_tail_bytes"] > 0
    assert selector_item["errors"]

    # Directory member hash, extra member and mode tampering are detected.
    directory = _private_dir(root / "snapshots")
    _write_private(directory / "one.txt", "one\n")
    _write_private(directory / "two.txt", "two\n")
    directory_set = create_backup_set(
        {"control_recovery_snapshots": directory},
        tmp_path / "directory-backup",
        required_roles=["control_recovery_snapshots"], reserve_bytes=0)
    directory_manifest = Path(directory_set["manifest_path"])
    directory_backup = (
        tmp_path / "directory-backup" / "control_recovery_snapshots")
    assert validate_backup_set(
        directory_manifest,
        required_roles=["control_recovery_snapshots"])["ok"] is True
    (directory_backup / "one.txt").write_text("bad\n", encoding="utf-8")
    os.chmod(directory_backup / "one.txt", 0o600)
    hash_report = validate_backup_set(
        directory_manifest,
        required_roles=["control_recovery_snapshots"])
    assert hash_report["ok"] is False
    assert any(
        "directory_member_hash_mismatch" in error
        for error in hash_report["errors"])
    _write_private(directory_backup / "one.txt", "one\n")
    _write_private(directory_backup / "extra.txt", "extra\n")
    extra_report = validate_backup_set(
        directory_manifest,
        required_roles=["control_recovery_snapshots"])
    assert extra_report["ok"] is False
    assert any(
        "directory_member_extra:extra.txt" in error
        for error in extra_report["errors"])
    (directory_backup / "extra.txt").unlink()
    os.chmod(directory_backup / "one.txt", 0o644)
    mode_report = validate_backup_set(
        directory_manifest,
        required_roles=["control_recovery_snapshots"])
    assert mode_report["ok"] is False
    assert any(
        "directory_member_mode" in error for error in mode_report["errors"])
    with pytest.raises(RecoveryValidationError, match="validation failed"):
        rehearse_restore_set(
            directory_manifest, tmp_path / "directory-restore",
            required_roles=["control_recovery_snapshots"], reserve_bytes=0)
    assert not (tmp_path / "directory-restore").exists()


def test_cli_verify_and_rehearsal_flow(tmp_path, capsys):
    root = _private_dir(tmp_path / "sources")
    config = _write_private(root / "config.toml", "cli synthetic\n")
    system_log = _make_system_log_db(root / "system-log.sqlite")
    selector = _make_selector_audit(root / "pcu-dual-selector-audit.jsonl")
    directory = _private_dir(root / "control-profiles")
    _write_private(directory / "profile.json", '{"profile":"synthetic"}\n')
    sources = {
        "config": config,
        "system_log_db": system_log,
        "pcu_dual_selector_audit": selector,
        "control_profiles": directory,
    }
    manifest = create_backup_set(
        sources, tmp_path / "cli-backup", full_check=True, reserve_bytes=0,
        declare_complete_scope=True)
    manifest_path = Path(manifest["manifest_path"])

    assert main(["verify", "--manifest", str(manifest_path), "--quick"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["format"] == "ari-sofar-recovery-validation/1"
    assert any(
        item["kind"] == "pcu_selector_audit"
        for item in report["audit_chain_checks"])
    assert any(
        item["role"] == "control_profiles"
        for item in report["entries"])
    assert any(
        entry["role"] == "system_log_db" and
        entry["store_kind"] == "system_log"
        for entry in report["entries"])

    restore_dir = tmp_path / "cli-restore"
    assert main([
        "rehearsal", "--manifest", str(manifest_path),
        "--destination", str(restore_dir), "--quick",
        "--reserve-bytes", "0",
    ]) == 0
    rehearsal = json.loads(capsys.readouterr().out)
    assert rehearsal["ok"] is True
    assert rehearsal["format"] == "ari-sofar-restore-rehearsal/1"
    assert Path(rehearsal["report_path"]).is_file()
    assert stat.S_IMODE(Path(rehearsal["report_path"]).stat().st_mode) == 0o600
    assert stat.S_IMODE(restore_dir.stat().st_mode) == 0o700
    assert (restore_dir / "config.toml").read_text() == "cli synthetic\n"

    # Existing destination is refused without mutation.
    assert main([
        "rehearsal", "--manifest", str(manifest_path),
        "--destination", str(restore_dir), "--quick",
        "--reserve-bytes", "0",
    ]) == 2
    assert (restore_dir / "config.toml").read_text() == "cli synthetic\n"
    capsys.readouterr()

    # Tampered backup fails CLI verify/rehearsal cleanly.
    tampered = tmp_path / "cli-backup" / "config.toml"
    tampered.write_text("cli tampered\n", encoding="utf-8")
    os.chmod(tampered, 0o600)
    assert main(["verify", "--manifest", str(manifest_path), "--quick"]) == 2
    failed = json.loads(capsys.readouterr().out)
    assert failed["ok"] is False
    assert any("sha256_mismatch" in error for error in failed["errors"])
    bad_dest = tmp_path / "cli-bad-restore"
    assert main([
        "rehearsal", "--manifest", str(manifest_path),
        "--destination", str(bad_dest), "--quick", "--reserve-bytes", "0",
    ]) == 2
    assert not bad_dest.exists()
    assert "validation failed" in capsys.readouterr().err


def test_known_companion_and_generic_sqlite_store_verification(tmp_path):
    stores: list[tuple[Path, str, object]] = []
    system_log = _make_system_log_db(tmp_path / "system-log.sqlite")
    stores.append((system_log, "system_log", 1))
    control_audit = _make_control_audit_db(tmp_path / "control-audit.sqlite")
    stores.append((control_audit, "control_audit", 1))
    ems_db = _make_ems_db(tmp_path / "ems.sqlite")
    stores.append((ems_db, "ems_research", 1))
    summaries = tmp_path / "summaries.sqlite3"
    SummaryStore(summaries, device_id="synthetic").close()
    os.chmod(summaries, 0o600)
    stores.append((summaries, "summaries", None))
    recording = tmp_path / "recording.sqlite3"
    LocalAcquisitionRecorder(
        recording, device_id="synthetic", catalogue_id="cat",
        catalogue_version="1").close()
    os.chmod(recording, 0o600)
    stores.append((recording, "recording", None))
    meter = tmp_path / "meter.sqlite"
    MeterStore(meter).close()
    os.chmod(meter, 0o600)
    stores.append((meter, "meter", 1))

    for source, expected_kind, expected_version in stores:
        report = check_database(source, full=True, foreign_keys=True)
        assert report["ok"] is True, (expected_kind, report)
        assert report["store_kind"] == expected_kind
        assert report["version"] == report["store_version"]
        if expected_version is not None:
            assert report["store_version"] == expected_version
        backup = tmp_path / f"{expected_kind}-backup.sqlite"
        metadata = create_backup(source, backup)
        assert metadata["store_kind"] == expected_kind
        assert metadata["verification"]["ok"] is True
        assert metadata["schema_version"] == metadata["verification"]["schema"][
            "schema_version"]
        restored = tmp_path / f"{expected_kind}-restored.sqlite"
        restore_report = restore_backup(backup, restored, full_check=True)
        assert restore_report["store_kind"] == expected_kind
        assert restore_report["verification"]["ok"] is True
        assert check_database(restored, full=True)["ok"] is True

    # Missing required table on a known store fails closed.
    broken = tmp_path / "broken-system-log.sqlite"
    broken.write_bytes(system_log.read_bytes())
    connection = sqlite3.connect(broken)
    try:
        connection.execute("DROP TABLE system_log_events")
        connection.commit()
    finally:
        connection.close()
    os.chmod(broken, 0o600)
    broken_report = check_database(broken)
    assert broken_report["ok"] is False
    assert broken_report["store_kind"] == "system_log"
    assert "system_log_events" in broken_report["schema"]["missing_tables"]

    # Unknown/generic store requires an explicit store_kind; corrupt data fails.
    generic = tmp_path / "generic.sqlite"
    connection = sqlite3.connect(generic)
    try:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, v TEXT)")
        connection.execute("INSERT INTO items(v) VALUES ('x')")
        connection.commit()
    finally:
        connection.close()
    os.chmod(generic, 0o600)
    assert check_database(generic)["ok"] is False
    explicit = check_database(generic, full=True, store_kind="generic")
    assert explicit["ok"] is True
    assert explicit["store_kind"] == "generic"
    with pytest.raises(BackupError, match="verification failed"):
        create_backup(generic, tmp_path / "generic-fail.sqlite")
    assert not (tmp_path / "generic-fail.sqlite").exists()
    generic_backup = tmp_path / "generic-backup.sqlite"
    generic_metadata = create_backup(
        generic, generic_backup, store_kind="generic")
    assert generic_metadata["store_kind"] == "generic"
    assert generic_metadata["store_version"] is None
    restored_generic = tmp_path / "generic-restored.sqlite"
    assert restore_backup(
        generic_backup, restored_generic)["verification"]["ok"] is True
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"not a sqlite database")
    os.chmod(corrupt, 0o600)
    with pytest.raises(BackupError):
        check_database(corrupt, store_kind="generic")
    with pytest.raises(BackupError):
        create_backup(corrupt, tmp_path / "corrupt-backup.sqlite",
                      store_kind="generic")
    assert not (tmp_path / "corrupt-backup.sqlite").exists()
