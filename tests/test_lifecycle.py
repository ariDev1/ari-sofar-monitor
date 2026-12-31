"""Synthetic accelerated lifecycle management tests (no hardware/services)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

import pytest

from ari_sofar.control.audit import ControlAuditStore
from ari_sofar import lifecycle as lifecycle_module
from ari_sofar.lifecycle import Lifecycle, LifecycleError, _dependency_spec, _safe_json
from ari_sofar import revision as revision_module


ROOT = Path(__file__).parents[1]
BRANCH = "research/external-energy-management"


def shlex_quote(value):
    return shlex.quote(str(value))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _fake_systemctl(path: Path) -> None:
    path.write_text(f"""#!{sys.executable}
import json, os, sys
state_path = os.environ["FAKE_SYSTEMCTL_STATE"]
try:
    state = json.loads(open(state_path).read())
except Exception:
    state = {{"active": False, "enabled": False, "actions": []}}
args = sys.argv[1:]
if args and args[0] == "--user":
    args = args[1:]
cmd = args[0] if args else ""
state["actions"].append(cmd)
if cmd == "show-environment":
    pass
elif cmd == "show":
    print("ActiveState=" + ("active" if state["active"] else "inactive"))
    print("SubState=" + ("running" if state["active"] else "dead"))
    print("MainPID=" + ("4242" if state["active"] else "0"))
elif cmd == "is-enabled":
    print("enabled" if state["enabled"] else "disabled")
    if not state["enabled"]:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        open(state_path, "w").write(json.dumps(state))
        sys.exit(1)
elif cmd == "start":
    state["active"] = True
elif cmd == "stop":
    state["active"] = False
elif cmd == "enable":
    state["enabled"] = True
elif cmd == "disable":
    state["enabled"] = False
elif cmd == "daemon-reload":
    pass
else:
    pass
os.makedirs(os.path.dirname(state_path), exist_ok=True)
with open(state_path, "w") as handle:
    json.dump(state, handle)
""", encoding="utf-8")
    path.chmod(0o755)


def _base_files(version="1.0.0", frontend_marker="frontend-v1",
                dependencies='["aiohttp==3.14.3"]') -> dict[str, str]:
    return {
        ".gitignore": (
            ".venv*/\n.ari-sofar-runtime/\nconfig.toml\nconfig.ems.toml\n"
            "*.sqlite\n*.sqlite-*\n*.token\ncontrol-recovery-snapshots/\n"
            ".sofar-test-token\n"
        ),
        "pyproject.toml": (
            "[project]\n"
            'name = "ari-sofar-monitor"\n'
            f'version = "{version}"\n'
            'requires-python = ">=3.12"\n'
            f"dependencies = {dependencies}\n"
            "[project.optional-dependencies]\n"
            'solarman = ["pysolarmanv5==3.0.6"]\n'
            'rtu = ["pyserial==3.5"]\n'
            'gateway = ["pyserial==3.5"]\n'
        ),
        "src/ari_sofar/__init__.py": '__version__ = "1.0.0"\n',
        "src/ari_sofar/storage.py": "SCHEMA_VERSION = 9\n",
        "src/ari_sofar/cli.py": "def main():\n    return 0\n",
        "src/ari_sofar/web/frontend/index.html": f"<!doctype html><title>{frontend_marker}</title>\n",
        "src/ari_sofar/web/frontend/js/app.js": f"// {frontend_marker}\n",
        "registers/.keep": "",
    }


class FakeLifecycle(Lifecycle):
    """Lifecycle with synthetic API/probe and dependency installer."""

    def __init__(self, *args, fail_revisions=None, control_payload=None,
                 database_schema_version=None, database_identity_override=None,
                 legacy_application_metadata=False, application_overrides=None,
                 omit_application_fields=None, application_metadata_error=None,
                 control_error=None, **kwargs):
        super().__init__(*args, sleep=lambda _seconds: None, **kwargs)
        self.fail_revisions = set(fail_revisions or ())
        self.control_payload = control_payload
        self.database_schema_version = database_schema_version
        self.database_identity_override = database_identity_override
        self.legacy_application_metadata = legacy_application_metadata
        self.application_overrides = dict(application_overrides or {})
        self.omit_application_fields = set(omit_application_fields or ())
        self.application_metadata_error = application_metadata_error
        self.control_error = control_error
        self.control_calls = []
        self.application_metadata_calls = 0
        self.dependency_install_calls = []
        self.gateway_probe_calls = []

    def http_json(self, options, path, *, timeout=2.0):
        active = self._load_active()
        manifest = active.get("current") or {}
        if path == "/api/v1/version":
            return {"version": manifest.get("version") or "1.0.0", "api": "v1"}
        if path == "/api/v1/application":
            if manifest.get("revision") in self.fail_revisions:
                raise LifecycleError("synthetic startup failure")
            if self.application_metadata_error is not None:
                raise self.application_metadata_error
            self.application_metadata_calls += 1
            payload = {
                "identity_contract": revision_module.RUNTIME_IDENTITY_CONTRACT,
                "running_revision": manifest.get("revision"),
                "git_revision": manifest.get("revision"),
                "running_branch": manifest.get("branch"),
                "running_dirty": manifest.get("dirty"),
                "deployment_id": manifest.get("deployment_id"),
                "source_fingerprint": manifest.get("source_fingerprint"),
                "running_version": manifest.get("version"),
                "revision_source": "deployment_manifest",
                "local_repository_revision": None,
                "local_repository_branch": None,
                "upstream_revision": None,
                "upstream_ref": None,
            }
            if not self.legacy_application_metadata:
                schema = (self.database_schema_version
                          if self.database_schema_version is not None
                          else manifest.get("schema_version"))
                identity = (self.database_identity_override
                            if self.database_identity_override is not None
                            else lifecycle_module.database_identity(
                                self._config_database_path()))
                payload["database_schema_version"] = schema
                payload["database_identity"] = identity
            payload.update(self.application_overrides)
            for field in self.omit_application_fields:
                payload.pop(field, None)
            return payload
        if path == "/api/v1/devices":
            return {
                "devices": [{
                    "id": "inverter_test",
                    "acquisition": {"requested": True, "actual": "online"},
                    "communication": {"state": "successful_acquisition"},
                }],
                "workers": ["inverter_test"],
                "invalid_devices": [],
            }
        if path == "/api/v1/devices/inverter_test/acquisition":
            return {"requested": True, "actual": "online",
                    "updated_at": datetime.now(timezone.utc).isoformat()}
        if path.endswith("/control"):
            self.control_calls.append(path)
            if self.control_error is not None:
                raise self.control_error
            if self.control_payload is not None:
                return self.control_payload
            return {
                "session_active": False,
                "manual_research": {
                    "session_active": False,
                    "session": None,
                    "restoration": {"required": False},
                },
            }
        raise LifecycleError(f"unexpected synthetic path {path}")

    def _measure_environment(self, python_bin, pyproject_path):
        from ari_sofar.lifecycle import (_exact_requirement_pins,
                                         _lockfile_info, _normalize_dist_name,
                                         _pyproject_document)
        doc = _pyproject_document(pyproject_path)
        project = doc.get("project") if isinstance(doc.get("project"), dict) else {}
        _digest, requirements = _dependency_spec(pyproject_path)
        _lock_path, lock_pins, _lock_digest = _lockfile_info(pyproject_path)
        distributions = {}
        if project.get("name"):
            distributions[_normalize_dist_name(project["name"])] = str(
                project.get("version"))
        for name, version in _exact_requirement_pins(requirements).items():
            distributions[name] = version
        for name, version in lock_pins.items():
            distributions.setdefault(name, version)
        return {
            "python_version": platform.python_version(),
            "python_implementation": platform.python_implementation(),
            "distributions": distributions,
            "freeze": sorted(
                f"{name}=={version}" for name, version in distributions.items()),
        }

    def install_dependencies(self, pyproject_path):
        if self.dependencies_current(pyproject_path):
            return False
        digest, requirements = _dependency_spec(pyproject_path)
        self.dependency_install_calls.append(digest)
        self._build_dependency_marker(
            pyproject_path, self.python_bin, digest, requirements)
        return True

    def prepare_deployment_environment(self, manifest):
        directory = Path(manifest["deployment_dir"])
        pyproject = directory / "pyproject.toml"
        digest, requirements = _dependency_spec(pyproject)
        active = self._load_active()
        current_env = ((active.get("current") or {}).get("environment")
                       if isinstance(active.get("current"), dict) else None)
        if not isinstance(current_env, dict):
            current_env = {}
        marker_path = (self.state_dir / "dependency-environments" /
                       f"{digest}.json")
        if current_env.get("spec_hash") == digest and current_env.get("marker") \
                and Path(str(current_env["marker"])).is_file():
            return {"updated": False, "environment": dict(current_env)}
        updated = False
        if not marker_path.is_file():
            self.dependency_install_calls.append(digest)
            self._build_dependency_marker(
                pyproject, self.python_bin, digest, requirements, marker_path)
            updated = True
        environment = {
            "python": str(self.python_bin),
            "venv": str(self.python_bin.parent.parent),
            "spec_hash": digest,
            "marker": str(marker_path),
            "transactional": True,
        }
        return {"updated": updated, "environment": environment}

    def _probe_gateway(self, address, port, timeout=0.25):
        self.gateway_probe_calls.append((address, port))
        return False


def _git(cwd, *args):
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _make_git_repo(tmp_path: Path, files: dict[str, str] | None = None):
    work = tmp_path / "work"
    work.mkdir(parents=True)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "--quiet", str(remote)], check=True)
    subprocess.run(["git", "init", "--quiet", "-b", BRANCH, str(work)], check=True)
    _git(work, "config", "user.email", "synthetic@example.invalid")
    _git(work, "config", "user.name", "Synthetic Test")
    for relative, text in (files or _base_files()).items():
        _write(work / relative, text)
    venv_bin = work / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    wrapper = venv_bin / "python"
    wrapper.write_text(f"#!/usr/bin/env bash\nexec {shlex_quote(sys.executable)} \"$@\"\n")
    wrapper.chmod(0o755)
    shutil.copy2(work / "pyproject.toml", work / ".venv" / ".sofar-pyproject")
    _git(work, "add", ".")
    _git(work, "commit", "--quiet", "-m", "initial synthetic revision")
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "push", "--quiet", "-u", "origin", BRANCH)
    return work, remote


def _push_change(remote: Path, tmp_path: Path, *, version="1.0.1",
                 frontend_marker="frontend-v2", dependencies=None,
                 extra_files=None):
    clone = tmp_path / f"updater-{version}-{frontend_marker}"
    subprocess.run(["git", "clone", "--quiet", "--branch", BRANCH,
                    str(remote), str(clone)], check=True)
    _git(clone, "config", "user.email", "synthetic@example.invalid")
    _git(clone, "config", "user.name", "Synthetic Test")
    files = _base_files(version=version, frontend_marker=frontend_marker,
                        **({"dependencies": dependencies} if dependencies else {}))
    for relative, text in files.items():
        _write(clone / relative, text)
    for relative, text in (extra_files or {}).items():
        _write(clone / relative, text)
    _git(clone, "add", ".")
    _git(clone, "commit", "--quiet", "-m", f"synthetic {version} {frontend_marker}")
    _git(clone, "push", "--quiet", "origin", BRANCH)
    return _git(clone, "rev-parse", "HEAD")


def _prepare_workstation(tmp_path: Path, monkeypatch, *, files=None,
                         auto_start=False, extra_config="", port=None,
                         control_payload=None):
    work, remote = _make_git_repo(tmp_path, files)
    systemd_dir = tmp_path / "systemd-user"
    systemd_dir.mkdir()
    state_file = tmp_path / "fake-systemctl.json"
    state_file.write_text('{"active": false, "enabled": false, "actions": []}')
    fake_systemctl = tmp_path / "fake-systemctl"
    _fake_systemctl(fake_systemctl)
    port = port or 18788
    config = f"""database = "{work / 'ari-sofar.sqlite'}"
catalogue = "{work / 'registers/sofar_hyd_g3.toml'}"
retention_hours = 24

[service]
host = "127.0.0.1"
port = {port}
auto_start = {"true" if auto_start else "false"}
{extra_config}

[[devices]]
id = "inverter_test"
name = "Synthetic installation"
transport = "solarman_v5"
address = "192.0.2.10"
port = 8899
logger_serial = 12345
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
"""
    _write(work / "config.toml", config)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env = dict(os.environ)
    env.update({
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "ARI_SOFAR_SYSTEMD_DIR": str(systemd_dir),
        "FAKE_SYSTEMCTL_STATE": str(state_file),
        "ARI_SOFAR_START_TIMEOUT": "0.2",
        "ARI_SOFAR_STOP_TIMEOUT": "0.2",
        "ARI_SOFAR_DISABLE_SYSTEMD": "0",
    })
    lifecycle = FakeLifecycle(work, state_dir=work / ".ari-sofar-runtime",
                              systemctl_bin=str(fake_systemctl), env=env,
                              control_payload=control_payload)
    return work, remote, lifecycle, state_file


def _systemctl_state(path: Path) -> dict:
    return json.loads(path.read_text())


def _write_schema(path: Path, version: int) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_info(version INTEGER NOT NULL)")
        connection.execute("DELETE FROM schema_info")
        connection.execute("INSERT INTO schema_info VALUES (?)", (version,))
        connection.commit()
    finally:
        connection.close()


def test_start_stopped_and_already_running_is_idempotent(tmp_path, monkeypatch):
    work, _remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)

    def forbidden_install(*_args, **_kwargs):
        raise AssertionError("routine start must not install dependencies")

    # Deliberately make the real dependency installer fail if called.
    lifecycle.install_dependencies = forbidden_install
    first = lifecycle.start()
    assert first["started"] and not first["already_running"]
    assert first["managed_by"] == "systemd"
    assert first["pid"] == 4242
    assert first["url"].endswith(":18788/")
    unit = Path(lifecycle._unit_path()).read_text()
    assert "Managed by ari-sofar-monitor lifecycle" in unit
    assert str(lifecycle.launcher_path) in unit
    assert "ari_sofar.lifecycle" not in unit
    assert "UMask=0077" in unit
    launcher = lifecycle.launcher_path
    assert launcher.is_file() and stat.S_IMODE(launcher.stat().st_mode) == 0o700
    manifest = first["deployment"]
    assert manifest["launcher_sha256"] == hashlib.sha256(
        launcher.read_bytes()).hexdigest()
    assert _systemctl_state(state_file)["active"] is True

    before = _systemctl_state(state_file)["actions"][:]
    second = lifecycle.start()
    assert second["already_running"] and not second["started"]
    assert second["pid"] == 4242
    assert second["url"].endswith(":18788/")
    after = _systemctl_state(state_file)["actions"]
    assert after.count("start") == before.count("start")


def test_manual_and_automatic_startup_configuration(tmp_path, monkeypatch):
    # Default new installation: manual startup (unit installed but disabled).
    work_manual, _remote, manual, manual_state = _prepare_workstation(
        tmp_path / "manual", monkeypatch, auto_start=False)
    manual.start()
    assert _systemctl_state(manual_state)["active"] is True
    assert _systemctl_state(manual_state)["enabled"] is False
    assert manual.status()["automatic_startup"]["enabled"] is False

    work_auto, _remote, automatic, auto_state = _prepare_workstation(
        tmp_path / "auto", monkeypatch, auto_start=True)
    automatic.start()
    assert _systemctl_state(auto_state)["active"] is True
    assert _systemctl_state(auto_state)["enabled"] is True
    assert automatic.status()["automatic_startup"]["enabled"] is True

    # Existing enabled legacy unit with no explicit [service].auto_start must
    # preserve automatic startup until the owner explicitly transitions it.
    work_legacy, _remote_legacy, legacy, legacy_state = _prepare_workstation(
        tmp_path / "legacy", monkeypatch, auto_start=False)
    config = (work_legacy / "config.toml").read_text().replace(
        "auto_start = false\n", "")
    (work_legacy / "config.toml").write_text(config)
    unit_path = Path(legacy._unit_path())
    _write(unit_path, (
        "[Unit]\nDescription=Legacy\n[Service]\n"
        f"ExecStart={legacy.python_bin} -m ari_sofar.cli --config "
        f"{work_legacy / 'config.toml'} serve --host 127.0.0.1 --port 18788\n"
        "[Install]\nWantedBy=default.target\n"))
    legacy_state.write_text('{"active": false, "enabled": true, "actions": []}')
    legacy.start()
    assert _systemctl_state(legacy_state)["enabled"] is True
    assert list((work_legacy / ".ari-sofar-runtime" / "backups").glob("*.bak"))


def test_stop_restart_and_status_report_without_credentials(tmp_path, monkeypatch):
    work, _remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    lifecycle.start()
    status = lifecycle.status()
    assert status["application"]["running"] is True
    assert status["application"]["pid"] == 4242
    assert status["devices"][0]["id"] == "inverter_test"
    assert status["devices"][0]["acquisition"]["actual"] == "online"
    assert status["active_interfaces"][0]["interface_id"] == "legacy"
    assert status["control"]["active_sessions"] == []
    assert status["control"]["unresolved_restorations"] == []
    text = lifecycle.print_status(status)
    assert "Application: running" in text
    assert "http://127.0.0.1:18788/" in text
    assert "token" not in text.lower()

    stopped = lifecycle.stop()
    assert stopped["stopped"] and stopped["was_running"]
    assert _systemctl_state(state_file)["active"] is False
    assert lifecycle.status()["application"]["running"] is False
    stopped_again = lifecycle.stop()
    assert stopped_again["stopped"] and not stopped_again["was_running"]

    restarted = lifecycle.restart()
    assert restarted["pid"] == 4242
    assert _systemctl_state(state_file)["active"] is True
    restarted_again = lifecycle.restart()
    assert restarted_again["pid"] == 4242
    assert lifecycle.status()["application"]["running"] is True


def test_lifecycle_stop_timeout_has_margin_beyond_systemd(tmp_path, monkeypatch):
    work, _remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    default_env = {key: value for key, value in lifecycle.env.items()
                   if key != "ARI_SOFAR_STOP_TIMEOUT"}
    default_lifecycle = Lifecycle(work, state_dir=work / ".ari-sofar-runtime",
                                  env=default_env)
    assert default_lifecycle.systemd_stop_timeout == 30.0
    assert default_lifecycle.stop_timeout >= 40.0
    unit = default_lifecycle._render_unit(default_lifecycle.service_options())
    assert "TimeoutStopSec=30" in unit
    assert "Environment=MALLOC_ARENA_MAX=2" in unit
    assert default_lifecycle._launcher_env()["MALLOC_ARENA_MAX"] == "2"
    override_env = {**default_lifecycle.env, "MALLOC_ARENA_MAX": "4"}
    override_lifecycle = Lifecycle(
        work, state_dir=work / ".ari-sofar-runtime", env=override_env)
    assert override_lifecycle._launcher_env()["MALLOC_ARENA_MAX"] == "4"

    captured = []
    original = lifecycle._systemctl

    def spy(*args, **kwargs):
        captured.append((args, kwargs))
        return original(*args, **kwargs)

    lifecycle._systemctl = spy
    lifecycle.start()
    stopped = lifecycle.stop()
    assert stopped["stopped"] and stopped["was_running"]
    stop_calls = [item for item in captured
                  if item[0] and item[0][0] == "stop"]
    assert stop_calls
    assert stop_calls[-1][1]["timeout"] >= (
        default_lifecycle.systemd_stop_timeout + 10.0)


def test_unresolved_restoration_prevents_stop_restart_and_update(tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    lifecycle.start()
    audit_path = work / "ari-sofar-control-audit.sqlite"
    store = ControlAuditStore(audit_path)
    audit_id = store.begin_session(
        device_id="inverter_test", firmware="synthetic", operator="test",
        started_at=datetime.now(timezone.utc).isoformat())
    store.record_physical_command(
        audit_id,
        command={"command_id": "cmd-1", "command_type": "synthetic",
                 "device_id": "inverter_test"},
        physical_transmission=True)
    store.close()
    captures = work / "control-recovery-snapshots"
    captures.mkdir()
    _write(captures / "capture.json", json.dumps({
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "session-unresolved",
        "audit_session_id": audit_id,
        "device_id": "inverter_test",
        "original_values": {"energy_storage_mode": 0},
    }))
    lifecycle.control_payload = {
        "session_active": True,
        "manual_research": {
            "session_active": True,
            "session": {
                "session_id": "session-unresolved",
                "status": "in_progress",
                "recovery_requires_reconciliation": True,
            },
            "restoration": {"required": True},
        },
    }

    for action in (lifecycle.stop, lifecycle.restart,
                   lambda: lifecycle.update(branch=BRANCH)):
        with pytest.raises(LifecycleError, match="restoration|control session"):
            action()
        assert _systemctl_state(state_file)["active"] is True
    status = lifecycle.status()
    assert status["control"]["unresolved_restorations"]
    assert status["control"]["active_sessions"]

    # Starting after a manual stop is also refused while restoration remains.
    _systemctl_state(state_file)
    state = json.loads(state_file.read_text())
    state["active"] = False
    state_file.write_text(json.dumps(state))
    with pytest.raises(LifecycleError, match="restoration"):
        lifecycle.start()


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="requires Linux /proc")
def test_existing_standalone_process_detection_and_graceful_stop(tmp_path, monkeypatch):
    work, _remote, _lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    env = dict(_lifecycle.env)
    env["ARI_SOFAR_DISABLE_SYSTEMD"] = "1"
    standalone = FakeLifecycle(work, state_dir=work / ".ari-sofar-runtime",
                               systemctl_bin=None, env=env)
    config_path = work / "config.toml"
    child = subprocess.Popen([
        sys.executable, "-c", "import time; time.sleep(60)",
        "ari_sofar.cli", "--config", str(config_path), "serve",
    ])
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        deadline = time.time() + 2
        found = []
        while time.time() < deadline:
            found = standalone._scan_standalone()
            if any(item["pid"] == child.pid for item in found):
                break
            time.sleep(0.02)
        assert any(item["pid"] == child.pid for item in found)
        result = standalone.start()
        assert result["already_running"] and result["pid"] == child.pid
        stopped = standalone.stop()
        assert stopped["stopped"] and stopped["was_running"]
        assert child.wait(timeout=3) != 0
        assert unrelated.poll() is None  # unrelated process was never terminated
    finally:
        for process in (child, unrelated):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()


def test_version_consistent_running_update_preserves_previous_build(tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    first = lifecycle.start()
    old_manifest = first["deployment"]
    old_dir = Path(old_manifest["deployment_dir"])
    old_frontend = (old_dir / "src/ari_sofar/web/frontend/index.html").read_text()
    assert "frontend-v1" in old_frontend
    target = _push_change(remote, tmp_path)

    result = lifecycle.update(branch=BRANCH)
    assert result["updated"] and not result["up_to_date"]
    assert result["activated_revision"] == target
    assert result["installed_revision"] == old_manifest["revision"]
    assert result["was_running"] and result["running"]
    # Version-only changes reinstall project metadata (DEP-04).
    assert result["dependencies_updated"] is True
    assert result["previous_deployment"] == old_manifest["deployment_id"]
    active = lifecycle._load_active()
    new_manifest = active["current"]
    assert new_manifest["revision"] == target
    assert new_manifest["dirty"] is False
    assert active["previous"]["deployment_id"] == old_manifest["deployment_id"]
    new_dir = Path(new_manifest["deployment_dir"])
    assert "frontend-v2" in (new_dir / "src/ari_sofar/web/frontend/index.html").read_text()
    # Updating the working tree and activating a new snapshot never changes
    # the old immutable snapshot that may still be running during preparation.
    assert (old_dir / "src/ari_sofar/web/frontend/index.html").read_text() == old_frontend
    assert _git(work, "rev-parse", "HEAD") == target
    assert _systemctl_state(state_file)["active"] is True
    status = lifecycle.status()
    assert status["revisions"]["running"] == target
    assert status["revisions"]["installed_deployment"]["revision"] == target
    assert status["revisions"]["local_repository_revision"] == target

    # Revision API reads the deployment manifest, never the working tree.
    old_env = {"ARI_SOFAR_DEPLOYMENT_MANIFEST": str(old_dir / "release.json"),
               "HOME": lifecycle.env["HOME"]}
    previous = os.environ.get("ARI_SOFAR_DEPLOYMENT_MANIFEST")
    try:
        os.environ.update(old_env)
        info = revision_module.application_info()
        assert info["running_revision"] == old_manifest["revision"]
        assert info["local_repository_revision"] == target
        assert info["running_revision"] != info["local_repository_revision"]
    finally:
        if previous is None:
            os.environ.pop("ARI_SOFAR_DEPLOYMENT_MANIFEST", None)
        else:
            os.environ["ARI_SOFAR_DEPLOYMENT_MANIFEST"] = previous


def test_stopped_application_stays_stopped_after_verified_update(tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    first = lifecycle.start()
    lifecycle.stop()
    target = _push_change(remote, tmp_path, version="1.0.2",
                          frontend_marker="frontend-v3")
    result = lifecycle.update(branch=BRANCH)
    assert result["updated"] and not result["was_running"] and not result["running"]
    assert result["started_for_verification"] is True
    assert result["activated_revision"] == target
    assert _systemctl_state(state_file)["active"] is False
    assert lifecycle._load_active()["current"]["revision"] == target
    assert lifecycle._load_active()["previous"]["deployment_id"] == (
        first["deployment"]["deployment_id"])
    # A subsequent normal start uses the newly activated snapshot.
    started = lifecycle.start()
    assert started["started"] and started["deployment"]["revision"] == target


def test_failed_update_rolls_back_to_preserved_previous_build(tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    first = lifecycle.start()
    old_manifest = first["deployment"]
    old_dir = Path(old_manifest["deployment_dir"])
    target = _push_change(remote, tmp_path, version="1.0.3",
                          frontend_marker="frontend-broken")
    lifecycle.fail_revisions.add(target)
    with pytest.raises(LifecycleError, match="Update activation failed") as exc:
        lifecycle.update(branch=BRANCH)
    assert "previous deployment restarted and verified" in str(exc.value)
    active = lifecycle._load_active()
    assert active["current"]["deployment_id"] == old_manifest["deployment_id"]
    assert active["current"]["revision"] == old_manifest["revision"]
    assert Path(active["current"]["deployment_dir"]) == old_dir
    assert old_dir.is_dir() and old_dir.joinpath("release.json").is_file()
    assert _git(work, "rev-parse", "HEAD") == old_manifest["revision"]
    assert _systemctl_state(state_file)["active"] is True


def test_explicit_rollback_uses_preserved_previous_build_and_schema_guard(tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    first = lifecycle.start()
    old_manifest = first["deployment"]
    target = _push_change(remote, tmp_path, version="1.0.7",
                          frontend_marker="frontend-v7")
    lifecycle.update(branch=BRANCH)
    assert lifecycle._load_active()["current"]["revision"] == target
    rolled = lifecycle.update(rollback=True)
    assert rolled["rolled_back"] and rolled["running"]
    assert rolled["revision"] == old_manifest["revision"]
    assert lifecycle._load_active()["current"]["deployment_id"] == (
        old_manifest["deployment_id"])
    assert _systemctl_state(state_file)["active"] is True

    # A database migrated above the preserved deployment's schema blocks rollback.
    database = work / "ari-sofar.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE schema_info(version INTEGER NOT NULL)")
    connection.execute("INSERT INTO schema_info VALUES (10)")
    connection.commit()
    connection.close()
    lifecycle.database_schema_version = 10
    with pytest.raises(LifecycleError, match="schema"):
        lifecycle.update(rollback=True)
    assert _systemctl_state(state_file)["active"] is True


def test_private_configuration_credentials_database_and_snapshots_preserved(tmp_path, monkeypatch):
    work, remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    private_database = work / "ari-sofar.sqlite"
    connection = sqlite3.connect(private_database)
    connection.execute("CREATE TABLE schema_info(version INTEGER NOT NULL)")
    connection.execute("INSERT INTO schema_info VALUES (9)")
    connection.commit()
    connection.close()
    private_files = {
        "config.toml": (work / "config.toml").read_bytes(),
        "config.ems.toml": b"[ems]\nenabled = false\n",
        "gateway.token": b"synthetic-private-command-token\n",
        "ari-sofar.sqlite": private_database.read_bytes(),
    }
    for name, content in private_files.items():
        path = work / name
        if name != "ari-sofar.sqlite":
            path.write_bytes(content)
    snapshot_dir = work / "control-recovery-snapshots"
    snapshot_dir.mkdir()
    snapshot = snapshot_dir / "private-capture.json"
    store = ControlAuditStore(work / "ari-sofar-control-audit.sqlite")
    audit_id = store.begin_session(
        device_id="inverter_test", firmware="synthetic", operator="test")
    store.finish_session(audit_id, status="ended_after_physical_restoration")
    store.close()
    snapshot.write_text(json.dumps({
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "finished-session", "audit_session_id": audit_id,
        "device_id": "inverter_test"}))
    path_before = (work / "config.toml").read_bytes()
    _push_change(remote, tmp_path, version="1.0.4",
                 frontend_marker="frontend-v4")
    lifecycle.update(branch=BRANCH)
    assert (work / "config.toml").read_bytes() == path_before
    assert (work / "config.ems.toml").read_bytes() == private_files["config.ems.toml"]
    assert (work / "gateway.token").read_bytes() == private_files["gateway.token"]
    assert (work / "ari-sofar.sqlite").read_bytes() == private_files["ari-sofar.sqlite"]
    assert "finished-session" in snapshot.read_text()
    deployment = Path(lifecycle._load_active()["current"]["deployment_dir"])
    for forbidden in private_files:
        assert not (deployment / forbidden).exists()
    assert not (deployment / "control-recovery-snapshots").exists()


def test_dependencies_only_installed_when_requirement_spec_changes(tmp_path, monkeypatch):
    work, remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    lifecycle.start()
    target_same = _push_change(remote, tmp_path, version="1.0.5",
                               frontend_marker="frontend-v5")
    result = lifecycle.update(branch=BRANCH)
    assert result["dependencies_updated"] is True
    assert len(lifecycle.dependency_install_calls) == 1
    target_changed = _push_change(
        remote, tmp_path, version="1.0.6", frontend_marker="frontend-v6",
        dependencies='["aiohttp==3.14.3", "example-pin==1.2.3"]')
    result = lifecycle.update(branch=BRANCH)
    assert result["activated_revision"] == target_changed
    assert result["dependencies_updated"] is True
    assert len(lifecycle.dependency_install_calls) == 2


def test_live_control_response_format_is_detected(tmp_path, monkeypatch):
    work, _remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch,
        control_payload={
            "session_active": True,
            "manual_research": {
                "session_active": True,
                "session": {"session_id": "live-1", "status": "recovering",
                            "recovery_requires_reconciliation": True},
                "restoration": {"required": True},
            },
        })
    lifecycle.start()
    assert lifecycle.status()["control"]["unresolved_restorations"]
    with pytest.raises(LifecycleError, match="Refusing shutdown"):
        lifecycle.stop()
    assert _systemctl_state(state_file)["active"] is True


def test_application_revision_endpoint_separates_running_manifest_from_repo(tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import load_settings
    from ari_sofar.web.application import create_app

    work, _remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    repo_head = _git(work, "rev-parse", "HEAD")
    manifest = {
        "contract": "ari_sofar_deployment_v1",
        "deployment_id": "synthetic-dep-1",
        "version": "0.9.2.1",
        "revision": "b" * 40,
        "branch": BRANCH,
        "dirty": False,
        "schema_version": 9,
        "source_root": str(work),
    }
    manifest_path = tmp_path / "release.json"
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setenv("ARI_SOFAR_DEPLOYMENT_MANIFEST", str(manifest_path))
    settings = load_settings(work / "config.toml")

    async def check():
        app = create_app(settings, {}, settings.database, start_workers=False)
        async with TestClient(TestServer(app)) as client:
            version = await (await client.get("/api/v1/version")).json()
            assert set(version) == {"version", "api"}
            payload = await (await client.get("/api/v1/application")).json()
            assert payload["running_revision"] == "b" * 40
            assert payload["deployment_id"] == "synthetic-dep-1"
            assert payload["local_repository_revision"] == repo_head
            assert payload["running_revision"] != payload["local_repository_revision"]
            assert payload["revision_source"] == "deployment_manifest"

    asyncio.run(check())


def test_application_metadata_exposes_initialized_database_schema_and_identity(
        tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import load_settings
    from ari_sofar.storage import Store
    from ari_sofar.storage_support import database_identity
    from ari_sofar.web.application import create_app

    work, _remote, _lifecycle, _state_file = _prepare_workstation(
        tmp_path, monkeypatch)
    manifest = {
        "contract": "ari_sofar_deployment_v1",
        "deployment_id": "synthetic-metadata-dep",
        "version": "0.11.0",
        "revision": "e" * 40,
        "branch": BRANCH,
        "dirty": False,
        "schema_version": 9,
        "source_root": str(work),
    }
    manifest_path = tmp_path / "release.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("ARI_SOFAR_DEPLOYMENT_MANIFEST", str(manifest_path))
    settings = load_settings(work / "config.toml")
    store = Store(settings.database, defer_additive_indexes=True)
    initialized_schema = store.schema_version
    store.close()
    expected_identity = database_identity(settings.database)

    async def check():
        app = create_app(
            settings, {}, settings.database, start_workers=False,
            database_schema_version=initialized_schema)
        async with TestClient(TestServer(app)) as client:
            payload = await (await client.get("/api/v1/application")).json()
            assert payload["database_schema_version"] == initialized_schema == 9
            assert payload["database_identity"] == expected_identity
            raw = json.dumps(payload)
            assert str(settings.database) not in raw
            assert str(tmp_path) not in raw

    asyncio.run(check())


def test_update_uses_live_metadata_without_live_database_or_audit_access_and_legacy_migration(
        tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch)
    _write_schema(work / "ari-sofar.sqlite", 9)
    lifecycle.start()
    _push_change(remote, tmp_path, version="1.0.1",
                 frontend_marker="frontend-metadata-v2")

    original_open = lifecycle_module.open_sqlite_readonly

    def guarded_open(*args, **kwargs):
        assert not _systemctl_state(state_file)["active"], (
            "live measurement database opened while Viewer is running")
        return original_open(*args, **kwargs)

    original_disk = lifecycle._disk_control_state

    def guarded_disk(*args, **kwargs):
        assert not _systemctl_state(state_file)["active"], (
            "live control-audit database opened while Viewer is running")
        return original_disk(*args, **kwargs)

    monkeypatch.setattr(lifecycle_module, "open_sqlite_readonly", guarded_open)
    lifecycle._disk_control_state = guarded_disk
    result = lifecycle.update(branch=BRANCH)
    assert result["updated"] is True
    assert lifecycle.application_metadata_calls >= 1
    assert _systemctl_state(state_file)["active"] is True

    # Migration compatibility for a currently deployed managed Viewer that
    # predates database schema/identity metadata.
    lifecycle.application_metadata_calls = 0
    lifecycle.legacy_application_metadata = True
    _push_change(remote, tmp_path, version="1.0.2",
                 frontend_marker="frontend-legacy-v3")
    result = lifecycle.update(branch=BRANCH)
    assert result["updated"] is True
    assert lifecycle.application_metadata_calls >= 1
    assert _systemctl_state(state_file)["active"] is True


def test_update_restart_rollback_fail_closed_on_unverified_database_metadata(
        tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch)
    _write_schema(work / "ari-sofar.sqlite", 9)
    lifecycle.start()
    target = _push_change(remote, tmp_path, version="1.0.1",
                          frontend_marker="frontend-metadata-fail")
    active_before = lifecycle._load_active()

    original_open = lifecycle_module.open_sqlite_readonly

    def guarded_open(*args, **kwargs):
        assert not _systemctl_state(state_file)["active"], (
            "live measurement database opened while Viewer is running")
        return original_open(*args, **kwargs)

    monkeypatch.setattr(lifecycle_module, "open_sqlite_readonly", guarded_open)
    cases = [
        ({"application_metadata_error": LifecycleError("metadata unavailable")},
         "metadata"),
        ({"application_overrides": {"database_identity": "0" * 64}},
         "database identity"),
        ({"application_overrides": {"database_schema_version": None}},
         "schema"),
        ({"omit_application_fields": {"database_identity"}},
         "incomplete|identity"),
        ({"application_overrides": {"deployment_id": "other-deployment"}},
         "deployment identity"),
    ]
    for kwargs, pattern in cases:
        lifecycle.application_metadata_error = None
        lifecycle.application_overrides = {}
        lifecycle.omit_application_fields = set()
        for key, value in kwargs.items():
            setattr(lifecycle, key, value)
        with pytest.raises(LifecycleError, match=pattern):
            lifecycle.update(branch=BRANCH)
        assert _systemctl_state(state_file)["active"] is True
        assert lifecycle._load_active()["current"]["deployment_id"] == \
            active_before["current"]["deployment_id"]
        assert _git(work, "rev-parse", "HEAD") == \
            active_before["current"]["revision"]

    # Establish a previous deployment, then exercise restart and rollback
    # metadata identity failures without stopping the Viewer.
    lifecycle.application_metadata_error = None
    lifecycle.application_overrides = {}
    lifecycle.omit_application_fields = set()
    result = lifecycle.update(branch=BRANCH)
    assert result["updated"] is True
    active_after_update = lifecycle._load_active()
    assert active_after_update["current"]["revision"] == target

    lifecycle.application_overrides = {"deployment_id": "wrong-deployment"}
    with pytest.raises(LifecycleError, match="deployment identity"):
        lifecycle.restart()
    assert _systemctl_state(state_file)["active"] is True
    assert lifecycle._load_active()["current"]["deployment_id"] == \
        active_after_update["current"]["deployment_id"]

    lifecycle.application_overrides = {"database_identity": "f" * 64}
    with pytest.raises(LifecycleError, match="database identity"):
        lifecycle.update(rollback=True)
    assert _systemctl_state(state_file)["active"] is True
    assert lifecycle._load_active()["current"]["deployment_id"] == \
        active_after_update["current"]["deployment_id"]


def test_live_control_failure_fails_closed_without_stopping_or_audit_db_access(
        tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch)
    _write_schema(work / "ari-sofar.sqlite", 9)
    lifecycle.start()
    _push_change(remote, tmp_path, version="1.0.1",
                 frontend_marker="frontend-control-fail")
    active_before = lifecycle._load_active()

    original_disk = lifecycle._disk_control_state

    def forbidden_disk(*args, **kwargs):
        if _systemctl_state(state_file)["active"]:
            raise AssertionError(
                "control-audit database inspected while Viewer is running")
        return original_disk(*args, **kwargs)

    lifecycle._disk_control_state = forbidden_disk
    original_open = lifecycle_module.open_sqlite_readonly

    def guarded_open(*args, **kwargs):
        if _systemctl_state(state_file)["active"]:
            raise AssertionError(
                "measurement database opened while Viewer is running")
        return original_open(*args, **kwargs)

    monkeypatch.setattr(lifecycle_module, "open_sqlite_readonly", guarded_open)
    lifecycle.control_error = LifecycleError("control API unavailable")
    with pytest.raises(LifecycleError, match="Cannot verify active physical control sessions"):
        lifecycle.update(branch=BRANCH)
    assert _systemctl_state(state_file)["active"] is True
    assert lifecycle._load_active()["current"]["deployment_id"] == \
        active_before["current"]["deployment_id"]
    with pytest.raises(LifecycleError, match="Cannot verify active physical control sessions"):
        lifecycle.restart()
    assert _systemctl_state(state_file)["active"] is True

    # Establish a previous deployment for rollback, then repeat the live
    # control failure check.
    lifecycle.control_error = None
    lifecycle.update(branch=BRANCH)
    active_before_rollback = lifecycle._load_active()
    lifecycle.control_error = LifecycleError("control API unavailable")
    with pytest.raises(LifecycleError, match="Cannot verify active physical control sessions"):
        lifecycle.update(rollback=True)
    assert _systemctl_state(state_file)["active"] is True
    assert lifecycle._load_active()["current"]["deployment_id"] == \
        active_before_rollback["current"]["deployment_id"]


def test_update_post_stop_schema_failure_preserves_pointer_and_restarts_previous(
        tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch)
    _write_schema(work / "ari-sofar.sqlite", 9)
    first = lifecycle.start()
    old_manifest = first["deployment"]
    _push_change(remote, tmp_path, version="1.0.1",
                 frontend_marker="frontend-schema-downgrade",
                 extra_files={"src/ari_sofar/storage.py": "SCHEMA_VERSION = 8\n"})
    # Simulate authoritative live metadata claiming compatibility while the
    # actual quiescent database is still schema v9 (post-stop check catches it).
    lifecycle.database_schema_version = 8
    with pytest.raises(LifecycleError,
                       match="Post-stop database schema validation failed"):
        lifecycle.update(branch=BRANCH)
    assert _systemctl_state(state_file)["active"] is True
    active = lifecycle._load_active()
    assert active["current"]["deployment_id"] == old_manifest["deployment_id"]
    assert active["current"]["revision"] == old_manifest["revision"]
    assert _git(work, "rev-parse", "HEAD") == old_manifest["revision"]

    # With accurate metadata the downgrade is refused before any stop.
    lifecycle.database_schema_version = 9
    state_before = _systemctl_state(state_file)
    with pytest.raises(LifecycleError,
                       match="Prepared deployment supports database schema v8"):
        lifecycle.update(branch=BRANCH)
    state_after = _systemctl_state(state_file)
    assert state_after["active"] is True
    assert state_after["actions"].count("stop") == \
        state_before["actions"].count("stop")


def test_restart_live_schema_failure_and_rollback_post_stop_restore(
        tmp_path, monkeypatch):
    files = _base_files()
    files["src/ari_sofar/storage.py"] = "SCHEMA_VERSION = 8\n"
    work, remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch, files=files)
    _write_schema(work / "ari-sofar.sqlite", 8)
    first = lifecycle.start()
    _push_change(remote, tmp_path, version="1.0.1",
                 frontend_marker="frontend-schema-9")
    result = lifecycle.update(branch=BRANCH)
    assert result["updated"] is True
    active = lifecycle._load_active()
    current_id = active["current"]["deployment_id"]
    previous_id = active["previous"]["deployment_id"]
    assert previous_id == first["deployment"]["deployment_id"]

    # Restart refuses incompatible live metadata without stopping the Viewer.
    lifecycle.database_schema_version = 10
    stops_before = _systemctl_state(state_file)["actions"].count("stop")
    with pytest.raises(LifecycleError,
                       match="Cannot restart deployment supporting schema"):
        lifecycle.restart()
    assert _systemctl_state(state_file)["active"] is True
    assert _systemctl_state(state_file)["actions"].count("stop") == stops_before

    # Rollback refuses incompatible live metadata without stopping the Viewer.
    _write_schema(work / "ari-sofar.sqlite", 9)
    lifecycle.database_schema_version = 9
    stops_before = _systemctl_state(state_file)["actions"].count("stop")
    with pytest.raises(LifecycleError, match="rollback is incompatible"):
        lifecycle.update(rollback=True)
    assert _systemctl_state(state_file)["active"] is True
    assert _systemctl_state(state_file)["actions"].count("stop") == stops_before

    # If post-stop schema validation fails, keep the pre-rollback pointer and
    # restart the compatible current deployment.
    lifecycle.database_schema_version = 8
    with pytest.raises(LifecycleError,
                       match="Rollback activation failed.*restarted and verified"):
        lifecycle.update(rollback=True)
    assert _systemctl_state(state_file)["active"] is True
    active = lifecycle._load_active()
    assert active["current"]["deployment_id"] == current_id
    assert active["previous"]["deployment_id"] == previous_id


def test_run_executes_snapshot_code_and_frontend_revision(tmp_path, monkeypatch):
    work, _remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    started = lifecycle.start()
    manifest = started["deployment"]
    lifecycle.stop()
    captured = {}

    def fake_execve(path, argv, env):
        captured.update(path=path, argv=list(argv), env=dict(env))
        raise SystemExit(0)

    monkeypatch.setattr(lifecycle_module.os, "execve", fake_execve)
    monkeypatch.setattr(lifecycle_module.os, "chdir", lambda _path: None)
    with pytest.raises(SystemExit):
        lifecycle.run()
    assert captured["argv"][:2] == [
        str(lifecycle.python_bin), str(lifecycle.launcher_path)]
    assert "--config" in captured["argv"]
    assert "PYTHONPATH" not in captured["env"]
    assert captured["env"]["ARI_SOFAR_STATE_DIR"] == str(lifecycle.state_dir)
    assert manifest["launcher_sha256"] == hashlib.sha256(
        lifecycle.launcher_path.read_bytes()).hexdigest()

    # Catalogue assets under registers/ resolve from the active deployment
    # snapshot, not from a working tree that may already contain new files.
    from ari_sofar.devices import resolve_config_path
    snapshot_catalogue = Path(manifest["deployment_dir"]) / "registers/sofar_hyd_g3.toml"
    snapshot_catalogue.write_text("# snapshot catalogue\n")
    previous = os.environ.get("ARI_SOFAR_DEPLOYMENT_ROOT")
    try:
        os.environ["ARI_SOFAR_DEPLOYMENT_ROOT"] = manifest["deployment_dir"]
        resolved = resolve_config_path(work / "config.toml",
                                       "registers/sofar_hyd_g3.toml")
        assert resolved == snapshot_catalogue.resolve()
    finally:
        if previous is None:
            os.environ.pop("ARI_SOFAR_DEPLOYMENT_ROOT", None)
        else:
            os.environ["ARI_SOFAR_DEPLOYMENT_ROOT"] = previous
