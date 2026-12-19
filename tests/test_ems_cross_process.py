"""Cross-process EMS session ownership and crash-recovery coverage."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from ari_sofar.ems.store import (EmsResearchStore,
                                 session_lock_is_held)

from test_ems_runtime import (BASE_TIME, build_production_db, make_config,
                              synthetic_device)

ROOT = Path(__file__).parents[1]


def _env():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT / "tests"), env.get("PYTHONPATH", "")])
    return env


def _write_config(path: Path, database: Path) -> None:
    path.write_text(f'''[ems]
enabled = true
mode = "shadow"
decision_interval_s = 1.0
database = "{database}"
retention_hours = 24
recording_mode = "manual"
[ems.limits]
max_charge_w = 1000
max_discharge_w = 1000
max_grid_import_w = 2000
max_grid_export_w = 2000
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous", "zero_pcc"]
''', encoding="utf-8")


def _wait_path(path: Path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.03)
    assert path.exists(), f"timed out waiting for {path.name}"


def _recording_child(tmp_path: Path, database: Path, production: Path,
                     config: Path, *, started_at: str) -> tuple[subprocess.Popen, Path, Path]:
    ready = tmp_path / "recording-ready.txt"
    release = tmp_path / "recording-release.txt"
    script = tmp_path / "active_recording_child.py"
    script.write_text(f'''from pathlib import Path
import time
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.config import load_ems_config
from ari_sofar.ems.shadow import ShadowRunner
from ari_sofar.web.queries import EvidenceQueries
from test_ems_runtime import synthetic_device
cfg = load_ems_config({str(config)!r})
device = synthetic_device("inverter_home", "ARI synthetic")
runner = ShadowRunner(cfg, [device], {str(production)!r},
    adapter=ProductionMeasurementAdapter(EvidenceQueries({str(production)!r})))
sid = runner.start(started_at={started_at!r})
Path({str(ready)!r}).write_text(sid)
deadline = time.monotonic() + 30
while not Path({str(release)!r}).exists() and time.monotonic() < deadline:
    time.sleep(0.03)
runner.close(status="completed")
''', encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script)], env=_env())
    _wait_path(ready)
    return process, ready, release


def _replay_child(tmp_path: Path, database: Path, production: Path,
                  config: Path) -> tuple[subprocess.Popen, Path, Path, Path]:
    ready = tmp_path / "replay-ready.txt"
    release = tmp_path / "replay-release.txt"
    done = tmp_path / "replay-done.json"
    script = tmp_path / "active_replay_child.py"
    script.write_text(f'''from datetime import timedelta
import json
from pathlib import Path
import time
from ari_sofar.ems.config import load_ems_config
from ari_sofar.ems.replay import run_replay
from ari_sofar.ems.strategies import StrategyEngine
from test_ems_runtime import BASE_TIME, synthetic_device
cfg = load_ems_config({str(config)!r})
device = synthetic_device("inverter_home", "ARI synthetic")
original = StrategyEngine.run
def paused_run(self, *args, **kwargs):
    result = original(self, *args, **kwargs)
    Path({str(ready)!r}).write_text("started")
    deadline = time.monotonic() + 30
    while not Path({str(release)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.03)
    return result
StrategyEngine.run = paused_run
summary = run_replay({str(production)!r}, {str(database)!r}, cfg, [device],
    start={BASE_TIME.isoformat()!r},
    end={(BASE_TIME + timedelta(seconds=10)).isoformat()!r})
Path({str(done)!r}).write_text(json.dumps(summary))
''', encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(script)], env=_env())
    _wait_path(ready)
    return process, ready, release, done


def _finish_child(process, release: Path | None = None) -> None:
    if release is not None:
        release.write_text("release", encoding="utf-8")
    try:
        assert process.wait(timeout=15) == 0
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
        raise


def test_cross_process_active_recording_protected_and_crash_recovered(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1, 3, 4))
    config_path = tmp_path / "config.ems.toml"
    database = tmp_path / "cross-process-ems.sqlite"
    _write_config(config_path, database)
    old_start = (datetime.now(timezone.utc) -
                 timedelta(hours=48)).isoformat()
    process, ready, release = _recording_child(
        tmp_path, database, production, config_path, started_at=old_start)
    try:
        session_id = ready.read_text(encoding="utf-8").strip()
        # The parent is an independent process relative to the recording
        # child; its maintenance run must see the cross-process lock.
        store = EmsResearchStore(database)
        try:
            assert store.session(session_id)["status"] == "in_progress"
            lock_dir = Path(str(database) + ".locks")
            assert session_lock_is_held(database, session_id) is True
            assert len(list(lock_dir.glob("*.lock"))) == 1
            reconciled = store.reconcile_orphaned_sessions()
            assert reconciled["sessions_interrupted"] == 0
            pruned = store.prune_expired(
                24, now=datetime.now(timezone.utc) + timedelta(hours=25))
            assert pruned["sessions_deleted"] == 0
            assert pruned["sessions_preserved"] == 1
            assert store.session(session_id)["status"] == "in_progress"
            assert len(list(lock_dir.glob("*.lock"))) == 1
            assert session_lock_is_held(database, session_id) is True
        finally:
            store.close()
        _finish_child(process, release)
        store = EmsResearchStore(database)
        try:
            completed = store.session(session_id)
            assert completed["status"] == "completed"
            assert completed["ended_at"] is not None
            assert session_lock_is_held(database, session_id) is False
            assert not list(Path(str(database) + ".locks").glob("*.lock"))
        finally:
            store.close()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    # Crash recovery: an abruptly killed owner releases its OS lock, so the
    # interrupted session is conservatively marked interrupted (never
    # completed) and can then follow ordinary retention.
    crash_ready = tmp_path / "recording-ready.txt"
    crash_release = tmp_path / "recording-release.txt"
    crash_ready.unlink(missing_ok=True)
    crash_release.unlink(missing_ok=True)
    crashed, ready, _release = _recording_child(
        tmp_path, database, production, config_path, started_at=old_start)
    try:
        crashed_id = ready.read_text(encoding="utf-8").strip()
        crashed.kill()
        crashed.wait(timeout=5)
        store = EmsResearchStore(database)
        try:
            assert session_lock_is_held(database, crashed_id) is False
            reconciled = store.reconcile_orphaned_sessions()
            assert reconciled["sessions_interrupted"] == 1
            interrupted = store.session(crashed_id)
            assert interrupted["status"] == "interrupted"
            assert interrupted["status"] != "completed"
            assert interrupted["ended_at"] is None
            assert interrupted["summary"]["interrupted_reason"] == (
                "abandoned_in_progress_session")
            pruned = store.prune_expired(24)
            assert pruned["sessions_deleted"] == 1
            assert store.session(crashed_id) is None
        finally:
            store.close()
    finally:
        if crashed.poll() is None:
            crashed.kill()
            crashed.wait(timeout=5)


def test_cross_process_active_replay_preserved_then_finalized(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1, 3, 4))
    config_path = tmp_path / "config.ems.toml"
    database = tmp_path / "cross-process-replay-ems.sqlite"
    _write_config(config_path, database)
    process, ready, release, done = _replay_child(
        tmp_path, database, production, config_path)
    try:
        store = EmsResearchStore(database)
        try:
            sessions = store.sessions(limit=10)
            assert len(sessions) == 1
            session_id = sessions[0]["session_id"]
            assert sessions[0]["status"] == "in_progress"
            assert session_lock_is_held(database, session_id) is True
            # Another process must neither abandon nor prune the live replay.
            assert store.reconcile_orphaned_sessions()[
                "sessions_interrupted"] == 0
            pruned = store.prune_expired(
                24, now=datetime.now(timezone.utc) + timedelta(hours=25))
            assert pruned["sessions_deleted"] == 0
            assert pruned["sessions_preserved"] == 1
            assert store.session(session_id)["status"] == "in_progress"
        finally:
            store.close()
        _finish_child(process, release)
        summary = json.loads(done.read_text(encoding="utf-8"))
        assert summary["frame_count"] == 4
        store = EmsResearchStore(database)
        try:
            session = store.session(summary["session_id"])
            assert session["status"] in ("completed", "partial")
            assert session["status"] != "interrupted"
            assert session["ended_at"] is not None
            assert session["frame_count"] == 4
            assert session_lock_is_held(database, session["session_id"]) is False
        finally:
            store.close()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_cross_process_concurrent_create_close_and_maintenance_lock_races(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1, 3, 4))
    config_path = tmp_path / "config.ems.toml"
    database = tmp_path / "cross-process-race-ems.sqlite"
    _write_config(config_path, database)
    script = tmp_path / "racy_recording_child.py"
    script.write_text(f'''from pathlib import Path
import time
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.config import load_ems_config
from ari_sofar.ems.shadow import ShadowRunner
from ari_sofar.web.queries import EvidenceQueries
from test_ems_runtime import synthetic_device
cfg = load_ems_config({str(config_path)!r})
device = synthetic_device("inverter_home", "ARI synthetic")
for index in range(8):
    runner = ShadowRunner(cfg, [device], {str(production)!r},
        adapter=ProductionMeasurementAdapter(
            EvidenceQueries({str(production)!r})))
    try:
        runner.start()
        time.sleep(0.012)
    finally:
        runner.close(status="completed")
''', encoding="utf-8")
    children = [subprocess.Popen([sys.executable, str(script)], env=_env(),
                                 stderr=subprocess.PIPE, text=True)
                for _ in range(4)]
    maintenance_errors = []
    try:
        deadline = time.monotonic() + 30
        while any(child.poll() is None for child in children):
            if time.monotonic() > deadline:
                raise AssertionError("concurrent recording children timed out")
            store = EmsResearchStore(database)
            try:
                store.reconcile_orphaned_sessions()
                store.prune_expired(24)
            except Exception as exc:  # pragma: no cover - assertion below
                maintenance_errors.append(exc)
            finally:
                store.close()
            time.sleep(0.01)
        for child in children:
            _stdout, stderr = child.communicate(timeout=5)
            assert child.returncode == 0, stderr
        assert not maintenance_errors, maintenance_errors
        store = EmsResearchStore(database, readonly=True)
        try:
            sessions = store.sessions(limit=100)
            assert len(sessions) == 32
            assert all(item["status"] == "completed" for item in sessions)
            assert not list(Path(str(database) + ".locks").glob("*.lock"))
            assert session_lock_is_held(database, sessions[0]["session_id"]) is False
            assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            store.close()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
