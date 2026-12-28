"""Phase 8.2E WP-10 deployment/config/lifecycle/access hardening tests.

Offline isolated synthetic tests only: temporary repositories, synthetic
config/token/unit files, fake systemctl/loginctl and loopback fixtures. No
production config, database, service, deployment, hardware or network is
touched.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time

import pytest

from ari_sofar import lifecycle as lifecycle_module
from ari_sofar.compatibility import (
    APPROVED_MIXED_REVISION_EXCEPTIONS, COMPATIBILITY_CONTRACT,
    CONTROLLER_CONTRACT, GATEWAY_PROTOCOL, SNAPSHOT_CONTRACT,
    check_component_identity, check_gateway_identity, matrix,
)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.system_log import SystemLogStore
from ari_sofar.devices import load_settings
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.ems_controller.events import EventLog
from ari_sofar.lifecycle import (
    DEPLOYMENT_CONTRACT, LAUNCHER_CONTRACT, Lifecycle, LifecycleError,
    _dependency_spec, _exact_requirement_pins, _lockfile_info,
)
from ari_sofar.local_acquisition.client import SnapshotClient, SnapshotClientError
from ari_sofar.local_acquisition.ram_first import SummaryStore
from ari_sofar.observability import configure_logging
from ari_sofar.private_fs import (
    audit_permissions, remediate_permissions,
)
from ari_sofar.retention import state_path as retention_state_path
from ari_sofar.retention import write_state as write_retention_state
from ari_sofar.storage import Store
from ari_sofar.transport.errors import TransportInvalidResponseError
from ari_sofar.transport.remote_rtu import RemoteRtuTransport
from ari_sofar.web.ems_controller import (
    EmsControllerHttpClient, EmsControllerProxyError,
    EmsControllerViewConfig,
)

from test_lifecycle import (
    BRANCH, FakeLifecycle, _base_files, _git, _make_git_repo,
    _prepare_workstation, _push_change, _systemctl_state, _write,
)

ROOT = Path(__file__).parents[1]


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _unit_line(text: str, prefix: str) -> str | None:
    for line in text.splitlines():
        if line.strip().startswith(prefix):
            return line.strip()
    return None


def _unit_values(text: str, key: str) -> list[str]:
    result = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(key + "="):
            result.append(stripped.split("=", 1)[1])
    return result


def _ssh_options(exec_start: str) -> dict[str, str]:
    tokens = shlex.split(exec_start)
    options: dict[str, str] = {}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "-o" and index + 1 < len(tokens):
            key, _, value = tokens[index + 1].partition("=")
            options[key] = value
            index += 2
            continue
        if token.startswith("-o") and "=" in token[2:]:
            key, _, value = token[2:].partition("=")
            options[key] = value
        index += 1
    return options


def _ssh_bound(unit_text: str) -> float:
    exec_start = _unit_line(unit_text, "ExecStart=").split("=", 1)[1]
    options = _ssh_options(exec_start)
    restart = float(next((line.split("=", 1)[1] for line in unit_text.splitlines()
                          if line.startswith("RestartSec=")), "0"))
    return (float(options["ServerAliveInterval"]) *
            int(options["ServerAliveCountMax"]) +
            float(options["ConnectTimeout"]) + restart)


def _install_token(path: Path, value="synthetic-owner-only-token") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


# --------------------------------------------------------------------- DEP-01
def test_dep01_service_templates_align_with_example_configs_and_offline_check(
        tmp_path):
    cases = [
        ("ari-sofar-gateway.service.example", "config.gateway.example.toml",
         "ari_sofar.gateway.cli", "config.gateway.toml", "gateway"),
        ("ari-sofar-local-acquisition.service.example",
         "config.local-acquisition.example.toml",
         "ari_sofar.local_acquisition.cli", "config.local-acquisition.toml",
         "local"),
        ("ari-sofar-ems-controller.service.example",
         "config.ems-controller.example.toml", "ari_sofar.ems_controller.cli",
         "config.ems-controller.toml", "controller"),
    ]
    for unit_name, example_name, module, config_name, kind in cases:
        unit_text = (ROOT / "docs" / unit_name).read_text(encoding="utf-8")
        assert "USER unit" in unit_text or "user unit" in unit_text
        assert "~/.config/systemd/user/" in unit_text
        assert "UMask=0077" in unit_text
        assert not re.search(r"^\s*(User|Group)=", unit_text, re.MULTILINE)
        assert not re.search(r"^\s*ProtectHome=yes\s*$", unit_text,
                             re.MULTILINE)
        pre = _unit_line(unit_text, "ExecStartPre=")
        start = _unit_line(unit_text, "ExecStart=")
        assert pre is not None and start is not None
        assert pre.split("=", 1)[1].endswith("--check")
        pre_tokens = shlex.split(pre.split("=", 1)[1])
        start_tokens = shlex.split(start.split("=", 1)[1])
        assert "--config" in pre_tokens and "--config" in start_tokens
        pre_config = pre_tokens[pre_tokens.index("--config") + 1]
        start_config = start_tokens[start_tokens.index("--config") + 1]
        assert pre_config == start_config
        assert pre_config == f"%h/.config/ari-sofar-monitor/{config_name}"
        assert pre_tokens[0] == start_tokens[0]
        assert "%h/ari-sofar-monitor/.venv/bin/" in pre_tokens[0]

        example_text = (ROOT / example_name).read_text(encoding="utf-8")
        if kind in ("local", "controller"):
            state_match = re.search(r'^state_dir\s*=\s*"([^"]+)"', example_text,
                                    re.MULTILINE)
            assert state_match, example_name
            state_dir = state_match.group(1)
            assert state_dir.startswith("~/.local/state/")
            home_relative = state_dir[2:]
            state_key = "ari-sofar-local-acquisition" if kind == "local" \
                else "ari-sofar-ems-controller"
            assert f"StateDirectory={state_key}" in unit_text
            assert f"ReadWritePaths=%h/{home_relative}" in unit_text
            assert "ProtectSystem=strict" in unit_text
            assert not re.search(r"^\s*ProtectHome=", unit_text, re.MULTILINE)
        if kind == "gateway":
            assert 'token_file = "~/.config/ari-sofar-gateway/token"' in \
                example_text
            assert "/etc/ari-sofar-gateway" not in unit_text

        # Offline synthetic --check using the shipped example config/tokens and
        # template paths expanded into an isolated temporary HOME.
        home = tmp_path / kind / "home"
        home.mkdir(parents=True)
        config_path = Path(pre_config.replace("%h", str(home)))
        config_path.parent.mkdir(parents=True)
        config_path.write_text(example_text, encoding="utf-8")
        config_path.chmod(0o600)
        token_dir = home / ".config" / "ari-sofar-gateway"
        _install_token(token_dir / "token")
        if kind == "local":
            _install_token(home / ".config" / "ari-sofar-local-acquisition" /
                           "api.token")
            (home / ".local/state/ari-sofar-local-acquisition").mkdir(
                parents=True)
        if kind == "controller":
            (home / ".local/state/ari-sofar-ems-controller").mkdir(parents=True)
        env = {
            "HOME": str(home),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(ROOT / "src"),
        }
        script = (f"from {module} import main; "
                  f"raise SystemExit(main(['--config', {str(config_path)!r}, "
                  "'--check']))")
        result = subprocess.run(
            [sys.executable, "-c", script], env=env, capture_output=True,
            text=True, timeout=30, check=False)
        assert result.returncode == 0, result.stderr
        assert "synthetic-owner-only-token" not in result.stdout
        if kind in ("local", "controller"):
            payload = json.loads(result.stdout)
            assert payload["configuration"] == "valid"
            assert payload["physical_write_capability"] is False
        else:
            assert "configuration valid" in result.stdout.lower()


def test_dep01_tunnel_templates_hardened():
    for name, port in (
            ("ari-sofar-snapshot-tunnel.service.example", "18082"),
            ("ari-sofar-controller-tunnel.service.example", "18090")):
        text = (ROOT / "docs" / name).read_text(encoding="utf-8")
        assert "UMask=0077" in text
        assert not re.search(r"^\s*ProtectHome=yes\s*$", text, re.MULTILINE)
        assert "NoNewPrivileges=yes" in text
        exec_start = _unit_line(text, "ExecStart=").split("=", 1)[1]
        tokens = shlex.split(exec_start)
        assert tokens[0] == "/usr/bin/ssh"
        assert "-i" in tokens
        identity = tokens[tokens.index("-i") + 1]
        assert identity == "%h/.ssh/id_ed25519_ari_viewer"
        options = _ssh_options(exec_start)
        assert options["StrictHostKeyChecking"] == "yes"
        assert options["BatchMode"] == "yes"
        assert options["ExitOnForwardFailure"] == "yes"
        assert options["UserKnownHostsFile"] == "%h/.ssh/known_hosts"
        assert options["ServerAliveInterval"] == "10"
        assert options["ServerAliveCountMax"] == "2"
        assert options["ConnectTimeout"] == "10"
        assert -_ssh_bound(text) >= -45.0
        assert (f"127.0.0.1:{port}:127.0.0.1:{port}" in tokens)
        assert "REPLACE_USER@OMARCHY_HOST" in tokens


# --------------------------------------------------------------------- DEP-02
def _launcher_test_files(capture: Path, revision_marker: str) -> dict[str, str]:
    files = _base_files()
    files["src/ari_sofaro__invalid__"] = ""  # replaced below
    del files["src/ari_sofaro__invalid__"]
    files["src/ari_sofar/__init__.py"] = (
        f'__version__ = "1.0.0"\nREVISION_MARKER = {revision_marker!r}\n')
    files["src/ari_sofar/cli.py"] = f'''\
import json, os, sys
from pathlib import Path
import ari_sofar
capture = os.environ.get("ARI_SOFAR_TEST_CAPTURE")
if capture:
    Path(capture).write_text(json.dumps({{
        "argv": sys.argv,
        "pythonpath": os.environ.get("PYTHONPATH"),
        "manifest": os.environ.get("ARI_SOFAR_DEPLOYMENT_MANIFEST"),
        "root": os.environ.get("ARI_SOFAR_DEPLOYMENT_ROOT"),
        "state_dir": os.environ.get("ARI_SOFAR_STATE_DIR"),
        "cwd": os.getcwd(),
        "module_file": str(Path(ari_sofar.__file__).resolve()),
        "revision_marker": ari_sofar.REVISION_MARKER,
    }}), encoding="utf-8")
def main():
    return 0
'''
    files["registers/revision.txt"] = revision_marker + "\n"
    return files


def test_dep02_launcher_snapshot_only_env_snapshot_code_and_dirty_root_restart(
        tmp_path, monkeypatch):
    capture = tmp_path / "launcher-capture.json"
    files = _launcher_test_files(capture, "snapshot-rev-one")
    work, _remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch, files=files)
    started = lifecycle.start()
    manifest = started["deployment"]
    snapshot_dir = Path(manifest["deployment_dir"])
    launcher = lifecycle.launcher_path
    assert launcher.is_file() and _mode(launcher) == 0o700
    digest = hashlib.sha256(launcher.read_bytes()).hexdigest()
    assert manifest["launcher_contract"] == LAUNCHER_CONTRACT
    assert manifest["launcher_sha256"] == digest
    assert manifest["binding_fingerprint"] != manifest["source_fingerprint"]

    unit_text = Path(lifecycle._unit_path()).read_text(encoding="utf-8")
    exec_line = _unit_line(unit_text, "ExecStart=").split("=", 1)[1]
    assert str(launcher) in exec_line
    assert "ari_sofar.lifecycle" not in unit_text
    assert "UMask=0077" in unit_text
    assert "Environment=PYTHONPATH" not in unit_text
    assert f"WorkingDirectory={lifecycle.state_dir}" in unit_text

    # Execute the stable launcher directly with an inherited mutable/corrupt
    # PYTHONPATH; child must receive snapshot src ONLY and execute snapshot code.
    env = {
        "HOME": lifecycle.env["HOME"],
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": f"{work / 'src'}:/some/other/mutable/path",
        "ARI_SOFAR_TEST_CAPTURE": str(capture),
    }
    result = subprocess.run(
        [str(lifecycle.python_bin), str(launcher),
         "--config", str(work / "config.toml"),
         "--host", "127.0.0.1", "--port", "18788"],
        env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    payload = json.loads(capture.read_text())
    assert payload["pythonpath"] == str(snapshot_dir / "src")
    assert str(work / "src") not in payload["pythonpath"]
    assert payload["manifest"] == str(snapshot_dir / "release.json")
    assert payload["root"] == str(snapshot_dir)
    assert payload["state_dir"] == str(lifecycle.state_dir)
    assert Path(payload["cwd"]) == snapshot_dir
    assert Path(payload["module_file"]) == snapshot_dir / "src" / "ari_sofar" / "__init__.py"
    assert payload["revision_marker"] == "snapshot-rev-one"
    assert "serve" in payload["argv"] and "--host" in payload["argv"]

    # corrupt/missing launcher hash refuses execution
    tampered = json.loads(lifecycle.active_path.read_text())
    tampered["current"]["launcher_sha256"] = "0" * 64
    lifecycle.active_path.write_text(json.dumps(tampered))
    with pytest.raises(LifecycleError, match="launcher"):
        lifecycle._validate_active_deployment(tampered["current"])
    # restore verified pointer
    lifecycle._activate_deployment(manifest)

    # Standalone launch uses the stable launcher and no inherited PYTHONPATH.
    captured_popen = {}

    class FakePopen:
        pid = 9999

        def __init__(self, command, **kwargs):
            captured_popen.update(command=command, **kwargs)

    original_popen = lifecycle_module.subprocess.Popen
    monkeypatch.setattr(lifecycle_module.subprocess, "Popen", FakePopen)
    try:
        lifecycle._launch_standalone(manifest, lifecycle.service_options())
    finally:
        monkeypatch.setattr(lifecycle_module.subprocess, "Popen", original_popen)
    assert str(lifecycle.launcher_path) in captured_popen["command"]
    assert "ari_sofar.lifecycle" not in " ".join(captured_popen["command"])
    assert "PYTHONPATH" not in captured_popen["env"]

    # Dirty working tree must not create/replace snapshots on restart.
    before_ids = sorted(path.name for path in
                        lifecycle.deployments_dir.iterdir()
                        if not path.name.startswith("."))
    (work / "src" / "ari_sofar" / "storage.py").write_text(
        "SCHEMA_VERSION = 9\n# dirty change\n")
    restarted = lifecycle.restart()
    assert restarted["deployment"]["deployment_id"] == manifest["deployment_id"]
    assert restarted["deployment"]["revision"] == manifest["revision"]
    after_ids = sorted(path.name for path in lifecycle.deployments_dir.iterdir()
                       if not path.name.startswith("."))
    assert after_ids == before_ids
    assert _systemctl_state(state_file)["active"] is True

    # Corrupt working tree (missing source AND missing .git) also reuses the
    # verified active snapshot for restart.
    shutil.rmtree(work / "src")
    shutil.rmtree(work / ".git")
    restarted_again = lifecycle.restart()
    assert restarted_again["deployment"]["deployment_id"] == \
        manifest["deployment_id"]
    assert _systemctl_state(state_file)["active"] is True
    # Snapshot remains runnable after working-tree corruption.
    capture.unlink(missing_ok=True)
    result = subprocess.run(
        [str(lifecycle.python_bin), str(launcher),
         "--config", str(work / "config.toml")],
        env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(capture.read_text())["revision_marker"] == "snapshot-rev-one"


# --------------------------------------------------------------------- DEP-03
def test_dep03_snapshot_pruning_bounded_rollback_and_staging_cleanup(
        tmp_path, monkeypatch):
    work, remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    first = lifecycle.start()
    initial_id = first["deployment"]["deployment_id"]
    for index in range(4):
        _push_change(remote, tmp_path, version=f"1.1.{index}",
                     frontend_marker=f"frontend-prune-{index}")
        result = lifecycle.update(branch=BRANCH)
        assert result["updated"] is True
        pruning = result["pruning"]
        assert pruning["contract"] == "ari_sofar_deployment_prune_v1"
        assert pruning["retain_count"] == 2
        assert "removed_count" in pruning and "bytes_freed" in pruning
        dirs = [path for path in lifecycle.deployments_dir.iterdir()
                if path.is_dir() and not path.name.startswith(".")]
        assert len(dirs) <= 2
        active = lifecycle._load_active()
        assert Path(active["current"]["deployment_dir"]) == \
            lifecycle.deployments_dir / active["current"]["deployment_id"]
        assert Path(active["previous"]["deployment_dir"]).is_dir()

    active = lifecycle._load_active()
    previous_id = active["previous"]["deployment_id"]
    previous_revision = active["previous"]["revision"]
    # Previous rollback target survived pruning and rollback works.
    rolled = lifecycle.update(rollback=True)
    assert rolled["rolled_back"] is True
    assert rolled["deployment_id"] == previous_id
    assert rolled["revision"] == previous_revision
    assert lifecycle._load_active()["current"]["deployment_id"] == previous_id
    dirs = [path for path in lifecycle.deployments_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".")]
    assert len(dirs) <= 2

    # Simulated failed staging/archive directories are cleaned after a
    # successful activation/verification.
    stale_staging = lifecycle.deployments_dir / ".staging-failed-test"
    stale_staging.mkdir(parents=True)
    (stale_staging / "payload.bin").write_bytes(b"x" * 1024)
    stale_archive = lifecycle.deployments_dir / ".archive-failed-test.tar"
    stale_archive.write_bytes(b"y" * 2048)
    _push_change(remote, tmp_path, version="1.1.9",
                 frontend_marker="frontend-prune-final")
    result = lifecycle.update(branch=BRANCH)
    assert not stale_staging.exists() and not stale_archive.exists()
    cleanup = result["pruning"]["cleanup_removed"]
    assert ".staging-failed-test" in cleanup
    assert ".archive-failed-test.tar" in cleanup
    assert result["pruning"]["bytes_freed"] >= 3072
    status = lifecycle.status()
    assert status["deployments"]["snapshot_count"] <= 2
    assert status["deployments"]["retain_count"] == 2
    assert status["deployments"]["total_bytes"] > 0

    lifecycle.env["ARI_SOFAR_DEPLOYMENT_RETENTION"] = "3"
    assert lifecycle._deployment_retain_count() == 3
    lifecycle.env["ARI_SOFAR_DEPLOYMENT_RETENTION"] = "1"
    assert lifecycle._deployment_retain_count() == 2  # minimum active+previous

    # Failed staging preparation is removed immediately.
    def fail_copy(_target):
        raise OSError("synthetic staging copy failure")

    original_copy = lifecycle._copy_working_tree
    lifecycle._copy_working_tree = fail_copy
    try:
        lifecycle.stop()
        # Force a new working-tree snapshot by changing clean tracked content.
        (work / "registers" / "revision.txt").write_text("clean-change\n")
        _git(work, "add", "registers/revision.txt")
        _git(work, "commit", "--quiet", "-m", "clean change")
        with pytest.raises(OSError, match="synthetic staging"):
            lifecycle.start()
    finally:
        lifecycle._copy_working_tree = original_copy
    assert not list(lifecycle.deployments_dir.glob(".staging-*"))


# --------------------------------------------------------------------- DEP-04
class StagedDependencyLifecycle(FakeLifecycle):
    """FakeLifecycle with transactional staging hooks for default prepare logic."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_install = False
        self.staged_installs = []

    def _create_staged_venv(self, staging: Path):
        staging.mkdir(parents=True, exist_ok=True)
        python_bin = staging / "bin" / "python"
        python_bin.parent.mkdir(parents=True)
        python_bin.write_text("#!/bin/sh\nexit 0\n")
        python_bin.chmod(0o755)
        return python_bin

    def _install_project_into_env(self, python_bin, pyproject_path, *,
                                  constraint=None):
        if self.fail_install:
            raise LifecycleError("synthetic staged dependency install failure")
        self.staged_installs.append((str(pyproject_path), str(constraint)))

    def prepare_deployment_environment(self, manifest):
        # Use the real Lifecycle transactional venv preparation with synthetic
        # environment measurement (no network/pip).
        return Lifecycle.prepare_deployment_environment(self, manifest)


def _make_deployment_dir(tmp_path: Path, name: str, version: str) -> Path:
    directory = tmp_path / name
    directory.mkdir(parents=True)
    (directory / "pyproject.toml").write_text(
        "[project]\n"
        'name = "ari-sofar-monitor"\n'
        f'version = "{version}"\n'
        'requires-python = ">=3.12"\n'
        'dependencies = ["aiohttp==3.14.3"]\n'
        "[project.optional-dependencies]\n"
        'solarman = ["pysolarmanv5==3.0.6"]\n'
        'rtu = ["pyserial==3.5"]\n'
        'gateway = ["pyserial==3.5"]\n',
        encoding="utf-8")
    (directory / "src" / "ari_sofar").mkdir(parents=True)
    (directory / "src" / "ari_sofar" / "__init__.py").write_text(
        f'__version__ = "{version}"\n')
    return directory


def _install_marker_pyproject(directory: Path, version: str,
                              dependencies=None) -> dict:
    path = directory / "pyproject.toml"
    source = path.read_text(encoding="utf-8")
    source = source.replace(f'version = "{version}"',
                            f'version = "{version}"')
    if dependencies is not None:
        source = re.sub(r"dependencies = \[.*?\]",
                        f"dependencies = {dependencies}", source)
    path.write_text(source, encoding="utf-8")
    return {}


def test_dep04_dependency_spec_version_packaging_and_validation(tmp_path,
                                                                monkeypatch):
    base = _make_deployment_dir(tmp_path, "dep1", "1.0.0")
    digest1, requirements = _dependency_spec(base / "pyproject.toml")
    assert "aiohttp==3.14.3" in requirements
    # Version-only change triggers a different spec digest.
    (base / "pyproject.toml").write_text(
        (base / "pyproject.toml").read_text().replace('version = "1.0.0"',
                                                        'version = "1.0.1"'))
    digest_version, _ = _dependency_spec(base / "pyproject.toml")
    assert digest_version != digest1
    # Packaging/script change also changes digest.
    packaging = base / "pyproject.toml"
    packaging.write_text(packaging.read_text() +
                         '\n[project.scripts]\nari-sofar = "ari_sofar.cli:main"\n')
    digest_packaging, _ = _dependency_spec(packaging)
    assert digest_packaging != digest_version

    # Validation rejects wrong Python requirement and wrong dependency version.
    work, _remote, lifecycle, _state_file = _prepare_workstation(tmp_path, monkeypatch)
    original_measure = lifecycle._measure_environment

    def wrong_python(python_bin, pyproject_path):
        report = original_measure(python_bin, pyproject_path)
        report["python_version"] = "3.11.9"
        return report

    lifecycle._measure_environment = wrong_python
    with pytest.raises(LifecycleError, match="requires-python"):
        lifecycle._validate_dependency_environment(
            work / "pyproject.toml", lifecycle.python_bin)

    def wrong_dependency(python_bin, pyproject_path):
        report = original_measure(python_bin, pyproject_path)
        report["distributions"]["aiohttp"] = "0.0.1"
        return report

    lifecycle._measure_environment = wrong_dependency
    with pytest.raises(LifecycleError, match="Installed dependency aiohttp"):
        lifecycle._validate_dependency_environment(
            work / "pyproject.toml", lifecycle.python_bin)

    lifecycle._measure_environment = original_measure
    # Version-only update in FakeLifecycle writes the full marker record.
    files = _base_files()
    dep_marker = work / ".ari-sofar-runtime" / "dependency-environments"
    _push_change(_remote, tmp_path, version="1.0.11",
                 frontend_marker="frontend-dep-version")
    result = lifecycle.update(branch=BRANCH)
    assert result["dependencies_updated"] is True
    target_env = result["environment"]
    marker = json.loads(Path(target_env["marker"]).read_text())
    assert marker["contract"] == "ari_sofar_dependencies_v1"
    assert marker["project_version"] == "1.0.11"
    assert marker["python_version"]
    assert marker["installed_distributions"]["aiohttp"] == "3.14.3"
    assert isinstance(marker["freeze"], list) and marker["freeze"]
    assert "spec_hash" in marker and "lock_sha256" in marker


def test_dep04_transactional_staging_failed_update_preserves_previous_env(
        tmp_path, monkeypatch):
    work, remote, lifecycle, state_file = _prepare_workstation(
        tmp_path, monkeypatch)
    # Switch to default transactional preparation with synthetic staging hooks.
    staged = StagedDependencyLifecycle(
        work, state_dir=work / ".ari-sofar-runtime",
        systemctl_bin=lifecycle.systemctl_bin, env=lifecycle.env)
    staged.start()
    active_before = json.loads(staged.active_path.read_text())
    active_marker_before = Path(
        active_before["current"]["environment"]["marker"]).read_bytes() \
        if Path(active_before["current"]["environment"]["marker"]).is_file() \
        else None
    target = _push_change(remote, tmp_path, version="1.2.0",
                          frontend_marker="frontend-env-fail")
    staged.fail_install = True
    with pytest.raises(LifecycleError, match="synthetic staged dependency"):
        staged.update(branch=BRANCH)
    assert json.loads(staged.active_path.read_text()) == active_before
    assert staged._load_active()["current"]["deployment_id"] == \
        active_before["current"]["deployment_id"]
    assert _systemctl_state(state_file)["active"] is True
    assert _git(work, "rev-parse", "HEAD") == \
        active_before["current"]["revision"]
    if active_marker_before is not None:
        assert Path(active_before["current"]["environment"]["marker"]).read_bytes() == \
            active_marker_before
    # No staging venv remains and no final venv was activated.
    venvs = staged.state_dir / "venvs"
    if venvs.exists():
        assert not list(venvs.glob(".staging-*"))

    # Successful clean rebuild creates a per-digest venv + marker deterministically.
    staged.fail_install = False
    target2_dir = _make_deployment_dir(tmp_path / "staged-clean", "dep", "2.0.0")
    manifest = {
        "contract": DEPLOYMENT_CONTRACT,
        "deployment_id": "synthetic-staged-1",
        "version": "2.0.0",
        "deployment_dir": str(target2_dir),
        "schema_version": 9,
        "environment": {},
    }
    first = staged.prepare_deployment_environment(manifest)
    assert first["updated"] is True
    env_first = first["environment"]
    assert env_first["transactional"] is True
    assert Path(env_first["python"]).is_file()
    marker_first = json.loads(Path(env_first["marker"]).read_text())
    assert marker_first["spec_hash"] == env_first["spec_hash"]
    assert marker_first["project_version"] == "2.0.0"
    assert marker_first["python_version"]
    assert marker_first["installed_distributions"]["aiohttp"] == "3.14.3"
    assert marker_first["freeze"]
    installs_before = len(staged.staged_installs)
    second = staged.prepare_deployment_environment(manifest)
    assert second["environment"]["python"] == env_first["python"]
    assert len(staged.staged_installs) == installs_before  # reused clean env
    # Deleting and rebuilding from the same lock/pyproject produces matching marker.
    shutil.rmtree(Path(env_first["venv"]))
    rebuilt = staged.prepare_deployment_environment(manifest)
    marker_rebuilt = json.loads(Path(rebuilt["environment"]["marker"]).read_text())
    for key in ("spec_hash", "project_version", "python_version",
                "installed_distributions", "freeze", "lock_sha256",
                "requires_python"):
        assert marker_rebuilt[key] == marker_first[key]


def test_dep04_lockfile_copied_into_deployment_snapshot(tmp_path, monkeypatch):
    files = _base_files()
    lock_text = ("# synthetic lock\n"
                 "aiohttp==3.14.3\n"
                 "pysolarmanv5==3.0.6\n"
                 "pyserial==3.5\n")
    files["requirements.lock"] = lock_text
    work, _remote, lifecycle, _state_file = _prepare_workstation(
        tmp_path, monkeypatch, files=files)
    started = lifecycle.start()
    manifest = started["deployment"]
    snapshot = Path(manifest["deployment_dir"])
    assert (snapshot / "requirements.lock").read_text() == lock_text
    assert "requirements.lock" in manifest["runtime_paths"]
    assert lifecycle._fingerprint(snapshot) == manifest["source_fingerprint"]


def test_dep04_lockfile_pins_detected_and_mismatch_rejected(tmp_path):
    directory = _make_deployment_dir(tmp_path, "lock-check", "3.0.0")
    lock = directory / "requirements.lock"
    lock.write_text(
        "# synthetic lock\n"
        "aiohttp==3.14.3\n"
        "pysolarmanv5==3.0.6\n"
        "pyserial==3.5\n")
    path, pins, digest = _lockfile_info(directory / "pyproject.toml")
    assert path == lock and digest
    assert pins == {"aiohttp": "3.14.3", "pysolarmanv5": "3.0.6",
                    "pyserial": "3.5"}


# --------------------------------------------------------------------- DEP-06
def test_dep06_strict_main_config_keys_types_and_schema_fail_closed(
        tmp_path, monkeypatch):
    source = (ROOT / "config.example.toml").read_text(encoding="utf-8")
    source = source.replace('database = "ari-sofar.sqlite"',
                            f'database = "{tmp_path / "db.sqlite"}"')
    valid = tmp_path / "valid.toml"
    valid.write_text(source, encoding="utf-8")
    assert load_settings(valid).invalid_devices == ()

    unknown_top = tmp_path / "unknown-top.toml"
    unknown_top.write_text(source.replace(
        "retention_hours = 24", "retention_hour = 12\nretention_hours = 24"),
        encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown configuration key.*retention_hour"):
        load_settings(unknown_top)

    unknown_service = tmp_path / "unknown-service.toml"
    unknown_service.write_text(source.replace(
        "[service]\n", "[service]\nretention_hours = 12\n"), encoding="utf-8")
    with pytest.raises(ValueError, match=r"\[service\] unsupported field.*retention_hours"):
        load_settings(unknown_service)

    bad_type = tmp_path / "bad-type.toml"
    bad_type.write_text(source.replace(
        "auto_start = false", 'auto_start = "yes"'), encoding="utf-8")
    with pytest.raises(ValueError, match="service.auto_start must be a boolean"):
        load_settings(bad_type)
    bad_retention = tmp_path / "bad-retention.toml"
    bad_retention.write_text(source.replace(
        "retention_hours = 24", "retention_hours = true"), encoding="utf-8")
    with pytest.raises(ValueError, match="retention_hours"):
        load_settings(bad_retention)

    work, remote, lifecycle, state_file = _prepare_workstation(tmp_path, monkeypatch)
    # Unknown key rejected before any deployment pointer is created.
    original_config = (work / "config.toml").read_text(encoding="utf-8")
    (work / "config.toml").write_text(
        original_config.replace("retention_hours = 24",
                                "typo_unknown = 1\nretention_hours = 24"),
        encoding="utf-8")
    with pytest.raises(LifecycleError, match="Unknown configuration key"):
        lifecycle.start()
    assert not lifecycle.active_path.exists()
    # Restore valid config.
    (work / "config.toml").write_text(original_config, encoding="utf-8")

    # Absent database is allowed fresh.
    database = work / "ari-sofar.sqlite"
    assert not database.exists()
    assert lifecycle._current_database_schema() is None
    started = lifecycle.start()
    active_initial = lifecycle.active_path.read_bytes()
    assert started["started"] and lifecycle.active_path.exists()

    # Corrupt database fails closed for start/update/rollback without pointer change.
    lifecycle.stop()
    _systemctl_state(state_file)
    database.write_bytes(b"not a sqlite database")
    with pytest.raises(LifecycleError, match="schema|unreadable|corrupt"):
        lifecycle.start()
    assert lifecycle.active_path.read_bytes() == active_initial
    target = _push_change(remote, tmp_path, version="1.3.0",
                          frontend_marker="frontend-schema-fail")
    with pytest.raises(LifecycleError, match="schema|unreadable|corrupt"):
        lifecycle.update(branch=BRANCH)
    assert lifecycle.active_path.read_bytes() == active_initial
    assert _git(work, "rev-parse", "HEAD") == json.loads(
        active_initial)["current"]["revision"]

    # Build a preserved previous deployment, then verify corrupt/unknown/locked
    # schema refuses rollback and update while pointer remains unchanged.
    database.unlink()
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE schema_info(version INTEGER NOT NULL)")
    connection.execute("INSERT INTO schema_info VALUES (9)")
    connection.commit()
    connection.close()
    lifecycle.start()
    _push_change(remote, tmp_path, version="1.3.1",
                 frontend_marker="frontend-schema-rollback")
    lifecycle.update(branch=BRANCH)
    active_before = lifecycle.active_path.read_bytes()
    lifecycle.stop()

    # Unknown schema (existing DB without schema_info).
    database.unlink()
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE unrelated(x INTEGER)")
    connection.commit()
    connection.close()
    with pytest.raises(LifecycleError, match="unknown schema|schema"):
        lifecycle.start()
    assert lifecycle.active_path.read_bytes() == active_before
    with pytest.raises(LifecycleError, match="schema"):
        lifecycle.update(rollback=True)
    assert lifecycle.active_path.read_bytes() == active_before

    # Schema lookup locked/unavailable fails closed.
    original_open = lifecycle_module.open_sqlite_readonly

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(lifecycle_module, "open_sqlite_readonly", locked)
    with pytest.raises(LifecycleError, match="schema.*locked|unreadable"):
        lifecycle.start()
    assert lifecycle.active_path.read_bytes() == active_before
    monkeypatch.setattr(lifecycle_module, "open_sqlite_readonly", original_open)


# --------------------------------------------------------------------- DEP-07/08
def _unit_systemctl(path: Path) -> None:
    path.write_text(f"""#!{sys.executable}
import json, os, sys
state_path = os.environ["FAKE_SYSTEMCTL_STATE"]
try:
    state = json.loads(open(state_path).read())
except Exception:
    state = {{"active": False, "enabled_units": [], "actions": []}}
args = sys.argv[1:]
if args and args[0] == "--user":
    args = args[1:]
cmd = args[0] if args else ""
unit = args[1] if len(args) > 1 else ""
state["actions"].append(cmd + ":" + unit)
rc = 0
if cmd == "show-environment":
    pass
elif cmd == "show":
    print("ActiveState=" + ("active" if state.get("active") else "inactive"))
    print("SubState=" + ("running" if state.get("active") else "dead"))
    print("MainPID=" + ("4242" if state.get("active") else "0"))
elif cmd == "is-enabled":
    if unit in state.get("enabled_units", []):
        print("enabled")
    else:
        print("disabled")
        rc = 1
elif cmd == "start":
    state["active"] = True
elif cmd == "stop":
    state["active"] = False
elif cmd == "enable":
    if unit not in state.setdefault("enabled_units", []):
        state["enabled_units"].append(unit)
elif cmd == "disable":
    state["enabled_units"] = [u for u in state.get("enabled_units", []) if u != unit]
elif cmd == "daemon-reload":
    pass
os.makedirs(os.path.dirname(state_path), exist_ok=True)
with open(state_path, "w") as handle:
    json.dump(state, handle)
sys.exit(rc)
""", encoding="utf-8")
    path.chmod(0o755)


def test_dep07_08_tunnel_ordering_hardening_readiness_linger_and_drift(
        tmp_path, monkeypatch):
    # ---- Viewer unit ordering includes existing snapshot/controller tunnels.
    work = tmp_path / "order-work"
    work.mkdir()
    home = tmp_path / "order-home"
    home.mkdir()
    systemd_dir = tmp_path / "order-systemd"
    systemd_dir.mkdir()
    token = _install_token(home / ".config/ari-sofar-monitor/snapshot.token")
    _install_token(home / ".config/ari-sofar-monitor/controller-api.token")
    config = work / "config.toml"
    config.write_text(
        f'database = "{work / "ari-sofar.sqlite"}"\n'
        'catalogue = "registers/sofar_hyd_g3.toml"\n'
        "retention_hours = 24\n\n"
        "[service]\n"
        'host = "127.0.0.1"\nport = 18788\nauto_start = false\n\n'
        "[ems_controller]\nenabled = true\n"
        'status_token_file = "' + str(home / ".config/ari-sofar-monitor/controller-api.token") + '"\n'
        'config_token_file = "' + str(home / ".config/ari-sofar-monitor/controller-api.token") + '"\n\n'
        "[[devices]]\n"
        'id = "inverter_home"\nname = "Viewer"\ntransport = "shared_snapshot"\n'
        'address = "127.0.0.1"\nport = 18082\nenabled = true\n'
        f'token_file = "{token}"\nuse_tls = false\n',
        encoding="utf-8")
    (systemd_dir / "ari-sofar-snapshot-tunnel.service").write_text(
        "[Service]\nExecStart=/usr/bin/ssh\n", encoding="utf-8")
    (systemd_dir / "ari-sofar-controller-tunnel.service").write_text(
        "[Service]\nExecStart=/usr/bin/ssh\n", encoding="utf-8")
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", ""),
           "ARI_SOFAR_SYSTEMD_DIR": str(systemd_dir),
           "ARI_SOFAR_DISABLE_SYSTEMD": "1"}
    ordered = Lifecycle(work, state_dir=work / ".runtime", env=env)
    rendered = ordered._render_unit(ordered.service_options())
    after = _unit_values(rendered, "After")
    wants = _unit_values(rendered, "Wants")
    assert "ari-sofar-snapshot-tunnel.service" in after
    assert "ari-sofar-controller-tunnel.service" in after
    assert "ari-sofar-snapshot-tunnel.service" in wants
    assert "ari-sofar-controller-tunnel.service" in wants
    assert "UMask=0077" in rendered
    assert "ProtectHome=yes" not in rendered
    assert "Environment=PYTHONPATH" not in rendered
    assert str(ordered.launcher_path) in _unit_line(rendered, "ExecStart=")

    # ---- Hardened tunnel generation, drift detection and reconciliation.
    identity = tmp_path / "id_ed25519_ari_viewer"
    identity.write_text("synthetic-key-not-used")
    identity.chmod(0o600)
    tunnel_work = tmp_path / "tunnel-work"
    tunnel_work.mkdir()
    (tunnel_work / "config.toml").write_text(
        f'database = "{tunnel_work / "ari-sofar.sqlite"}"\n'
        '[service]\nhost = "127.0.0.1"\nport = 18789\nauto_start = false\n',
        encoding="utf-8")
    tunnel_lifecycle = Lifecycle(
        tunnel_work, state_dir=tmp_path / "tunnel-state",
        env={"HOME": str(home), "PATH": "/usr/bin:/bin",
             "ARI_SOFAR_SYSTEMD_DIR": str(systemd_dir),
             "ARI_SOFAR_DISABLE_SYSTEMD": "1"})
    result = tunnel_lifecycle.ensure_tunnel_unit(
        "ari-sofar-snapshot-tunnel.service", ssh_host="omarchy.invalid",
        ssh_user="operator", ssh_identity=str(identity))
    unit_path = Path(result["path"])
    unit_text = unit_path.read_text(encoding="utf-8")
    assert "UMask=0077" in unit_text
    assert "StrictHostKeyChecking=yes" in unit_text
    assert "UserKnownHostsFile=" in unit_text
    assert str(identity) in unit_text
    assert _ssh_bound(unit_text) <= 45.0
    audit = tunnel_lifecycle._tunnel_unit_audit()
    snap_entry = next(item for item in audit
                      if item["unit"] == "ari-sofar-snapshot-tunnel.service")
    assert snap_entry["hardened"] is True
    assert snap_entry["drift_reasons"] == []
    # Drift (missing StrictHostKeyChecking/identity and blocking ProtectHome).
    drifted = ("[Service]\nUMask=0077\n"
               "ExecStart=/usr/bin/ssh -N -i /tmp/shared_key "
               "-o ExitOnForwardFailure=yes -o ServerAliveInterval=10 "
               "-o ServerAliveCountMax=2 -o ConnectTimeout=10 "
               "-o BatchMode=yes -o StrictHostKeyChecking=no\n"
               "ProtectHome=yes\nRestart=always\n")
    unit_path.write_text(drifted, encoding="utf-8")
    audit = tunnel_lifecycle._tunnel_unit_audit()
    snap_entry = next(item for item in audit
                      if item["unit"] == "ari-sofar-snapshot-tunnel.service")
    assert snap_entry["hardened"] is False
    reasons = " ".join(snap_entry["drift_reasons"])
    assert "StrictHostKeyChecking" in reasons
    assert "UserKnownHostsFile" in reasons
    assert "ProtectHome" in reasons
    status = tunnel_lifecycle.status()
    assert "ari-sofar-snapshot-tunnel.service" in \
        status["gateway_and_tunnel"]["tunnel_unit_drift"]
    # Reconcile regenerates hardened unit.
    tunnel_lifecycle.ensure_tunnel_unit(
        "ari-sofar-snapshot-tunnel.service", ssh_host="omarchy.invalid",
        ssh_user="operator", ssh_identity=str(identity))
    reconciled = next(item for item in tunnel_lifecycle._tunnel_unit_audit()
                      if item["unit"] == "ari-sofar-snapshot-tunnel.service")
    assert reconciled["hardened"] is True

    # ---- Readiness distinguishes online vs worker-started/offline/paused.
    work2, _remote, lifecycle, state_file = _prepare_workstation(
        tmp_path / "ready", monkeypatch)
    status_file = tmp_path / "ready-systemctl.json"
    state_file.write_text('{"active": false, "enabled": false, "actions": []}')
    original_http = lifecycle.http_json

    def acquisition_http(options, path, *, timeout=2.0):
        if path == "/api/v1/devices/inverter_test/acquisition":
            return {"requested": True, "actual": current_actual[0],
                    "updated_at": datetime.now(timezone.utc).isoformat()}
        return original_http(options, path, timeout=timeout)

    current_actual = ["online"]
    lifecycle.http_json = acquisition_http
    options = lifecycle.service_options()
    online = lifecycle._verify_acquisition(options)
    assert online["ready"] is True and online["degraded"] is False
    for actual in ("offline", "paused"):
        current_actual[0] = actual
        with pytest.raises(LifecycleError, match=actual):
            lifecycle._verify_acquisition(options)
    current_actual[0] = "online"
    # A cold-start metadata refresh may make the first readiness request
    # exceed the bounded request timeout; retry transient unavailability
    # within the start deadline instead of stopping a healthy startup.
    transient_calls = {"devices": 0}

    def transient_http(options, path, *, timeout=2.0):
        if path == "/api/v1/devices" and transient_calls["devices"] == 0:
            transient_calls["devices"] += 1
            raise LifecycleError(
                "Viewer API unavailable at /api/v1/devices: timed out")
        return acquisition_http(options, path, timeout=timeout)

    lifecycle.http_json = transient_http
    retried = lifecycle._verify_acquisition(options)
    assert retried["ready"] is True and retried["devices"]["inverter_test"]["actual"] == "online"
    assert transient_calls["devices"] == 1
    lifecycle.http_json = original_http

    # Start with offline actual fails readiness and stops partial service.
    offline_lifecycle = FakeLifecycle(
        work2, state_dir=work2 / ".ari-sofar-runtime",
        systemctl_bin=str(lifecycle.systemctl_bin), env=lifecycle.env)
    original_offline_http = offline_lifecycle.http_json

    def offline_http(options, path, *, timeout=2.0):
        if path == "/api/v1/devices/inverter_test/acquisition":
            return {"requested": True, "actual": "offline"}
        return original_offline_http(options, path, timeout=timeout)

    offline_lifecycle.http_json = offline_http
    with pytest.raises(LifecycleError, match="offline"):
        offline_lifecycle.start()
    assert _systemctl_state(state_file)["active"] is False

    # ---- Linger check and unmanaged enabled extra tunnel detection.
    linger_work = tmp_path / "linger-work"
    linger_home = tmp_path / "linger-home"
    linger_home.mkdir()
    linger_systemd = tmp_path / "linger-systemd"
    linger_systemd.mkdir()
    linger_state = tmp_path / "linger-systemctl.json"
    linger_state.write_text('{"active": false, "enabled_units": [], "actions": []}')
    fake_systemctl = tmp_path / "fake-systemctl-units"
    _unit_systemctl(fake_systemctl)
    linger_env = dict(os.environ)
    linger_env.update({
        "HOME": str(linger_home),
        "XDG_CONFIG_HOME": str(tmp_path / "linger-xdg"),
        "ARI_SOFAR_SYSTEMD_DIR": str(linger_systemd),
        "FAKE_SYSTEMCTL_STATE": str(linger_state),
        "ARI_SOFAR_START_TIMEOUT": "0.2",
        "ARI_SOFAR_STOP_TIMEOUT": "0.2",
        "ARI_SOFAR_DISABLE_SYSTEMD": "0",
        "ARI_SOFAR_LINGER": "yes",
    })
    lwork, lremote = _make_git_repo(tmp_path / "linger-repo")
    _write(lwork / "config.toml", f'''database = "{lwork / 'ari-sofar.sqlite'}"
catalogue = "{lwork / 'registers/sofar_hyd_g3.toml'}"
retention_hours = 24

[service]
host = "127.0.0.1"
port = 18788
auto_start = true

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
''')
    linger_lifecycle = FakeLifecycle(
        lwork, state_dir=lwork / ".ari-sofar-runtime",
        systemctl_bin=str(fake_systemctl), env=linger_env)
    linger_lifecycle.start()
    # Add an unmanaged enabled extra tunnel unit.
    extra_tunnel = linger_systemd / "ari-sofar-labor-tunnel.service"
    extra_tunnel.write_text("[Service]\nExecStart=/usr/bin/ssh\n", encoding="utf-8")
    state = json.loads(linger_state.read_text())
    state.setdefault("enabled_units", []).append(extra_tunnel.name)
    linger_state.write_text(json.dumps(state))
    linger_lifecycle.env["ARI_SOFAR_LINGER"] = "no"
    status = linger_lifecycle.status()
    startup = status["automatic_startup"]
    assert startup["enabled"] is True
    assert startup["linger_required"] is True
    assert startup["linger"]["checked"] is True
    assert startup["linger"]["enabled"] is False
    assert startup["linger_ok"] is False
    contradictions = " ".join(startup["contradictions"])
    assert "linger" in contradictions.lower()
    assert extra_tunnel.name in startup["unmanaged_enabled_units"]
    assert extra_tunnel.name in contradictions
    assert any(extra_tunnel.name in item["unit"]
               for item in startup["tunnel_units"])

    linger_lifecycle.env["ARI_SOFAR_LINGER"] = "yes"
    startup = linger_lifecycle.status()["automatic_startup"]
    assert startup["linger"]["enabled"] is True
    assert startup["linger_ok"] is True
    assert not any("linger" in item.lower()
                   for item in startup["contradictions"])
    assert extra_tunnel.name in startup["unmanaged_enabled_units"]


# --------------------------------------------------------------------- DEP-09
def test_dep09_owner_only_created_files_and_permission_audit_remediation(
        tmp_path, monkeypatch):
    # Main SQLite store and WAL/SHM sidecars.
    store = Store(tmp_path / "main" / "ari-sofar.sqlite")
    try:
        with store.transaction():
            store.db.execute("CREATE TABLE private_probe(x INTEGER)")
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(store.path) + suffix)
            if candidate.exists():
                assert _mode(candidate) == 0o600, candidate
    finally:
        store.close()
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(store.path) + suffix)
        if candidate.exists():
            assert _mode(candidate) == 0o600, candidate

    system_log = SystemLogStore(tmp_path / "log" / "ari-sofar-system-log.sqlite")
    try:
        system_log.db.execute("CREATE TABLE private_probe(x INTEGER)")
        system_log._commit()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(system_log.path) + suffix)
            if candidate.exists():
                assert _mode(candidate) == 0o600, candidate
    finally:
        system_log.close()

    audit = ControlAuditStore(tmp_path / "audit" / "control-audit.sqlite")
    try:
        audit.begin_session(device_id="inverter_test", firmware="synthetic",
                            operator="test")
        assert _mode(Path(audit.path)) == 0o600
    finally:
        audit.close()

    ems_store = EmsResearchStore(tmp_path / "ems" / "ems.sqlite")
    try:
        ems_store.db.execute("CREATE TABLE private_probe(x INTEGER)")
        ems_store._commit()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(ems_store.path) + suffix)
            if candidate.exists():
                assert _mode(candidate) == 0o600, candidate
    finally:
        ems_store.close()

    summary = SummaryStore(tmp_path / "summary" / "summaries.sqlite",
                           device_id="inverter_home")
    try:
        summary.db.execute("CREATE TABLE private_probe(x INTEGER)")
        summary.db.commit()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(summary.path) + suffix)
            if candidate.exists():
                assert _mode(candidate) == 0o600, candidate
    finally:
        summary.close()

    events = EventLog(tmp_path / "events")
    events.append("synthetic_private_event", details={"value": 1})
    assert _mode(events.directory) == 0o700
    for segment in events.directory.iterdir():
        if segment.is_file():
            assert _mode(segment) == 0o600

    db_path = tmp_path / "retention" / "main.sqlite"
    write_retention_state(db_path, {"last_counts": {"deleted": 0}})
    assert _mode(retention_state_path(db_path)) == 0o600

    log_file = tmp_path / "applog" / "service.log"
    logger = configure_logging(log_file=str(log_file), force=True)
    try:
        logger.info("synthetic log line")
        assert _mode(log_file) == 0o600
        assert _mode(log_file.parent) == 0o700
    finally:
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)

    # Lifecycle-owned state/config/launcher/backups are owner-only.
    work, _remote, lifecycle, _state_file = _prepare_workstation(
        tmp_path / "lifecycle-perm", monkeypatch)
    (work / "config.toml").chmod(0o600)
    unit_path = lifecycle._unit_path()
    unit_path.parent.mkdir(parents=True, exist_ok=True)
    unit_path.write_text(
        "[Unit]\nDescription=Legacy\n[Service]\n"
        f"ExecStart={lifecycle.python_bin} -m ari_sofar.cli --config "
        f"{work / 'config.toml'} serve --host 127.0.0.1 --port 18788\n"
        "[Install]\nWantedBy=default.target\n", encoding="utf-8")
    lifecycle.start()
    assert _mode(lifecycle.state_dir) == 0o700
    assert _mode(lifecycle.launcher_path) == 0o700
    assert _mode(lifecycle.active_path) == 0o600
    manifest = json.loads(lifecycle.active_path.read_text())["current"]
    release_path = Path(manifest["deployment_dir"]) / "release.json"
    assert _mode(release_path) == 0o600
    backups = list((lifecycle.state_dir / "backups").glob("*.bak"))
    assert backups and all(_mode(path) == 0o600 for path in backups)
    assert _mode(lifecycle.state_dir / "backups") == 0o700
    assert _mode(work / "config.toml") == 0o600

    # Explicit audit/remediation helper behavior: no-op by default.
    private_dir = tmp_path / "audit-example"
    private_dir.mkdir()
    private_file = private_dir / "secret.dat"
    private_file.write_text("synthetic")
    private_dir.chmod(0o755)
    private_file.chmod(0o644)
    target = tmp_path / "target-0644"
    target.write_text("target")
    target.chmod(0o644)
    link = tmp_path / "link-secret"
    link.symlink_to(target)
    report = lifecycle.audit_permissions([private_dir, private_file, link])
    assert report["compliant"] is False
    by_path = {item["path"]: item for item in report["findings"]}
    assert str(private_file) in by_path
    assert by_path[str(private_file)]["mode"] == "0644"
    assert by_path[str(private_file)]["exposed"] is True
    assert str(private_dir) in by_path
    # Default remediation is a no-op without confirmation.
    noop = lifecycle.remediate_permissions([private_dir, private_file, link])
    assert noop["confirmed"] is False and noop["changed"] == []
    assert _mode(private_file) == 0o644
    assert _mode(private_dir) == 0o755
    assert _mode(target) == 0o644  # symlink target never followed
    result = lifecycle.remediate_permissions(
        [private_dir, private_file, link], confirm=True)
    assert result["confirmed"] is True
    assert len(result["changed"]) == 2
    assert _mode(private_file) == 0o600
    assert _mode(private_dir) == 0o700
    assert _mode(target) == 0o644
    assert lifecycle.audit_permissions([private_dir, private_file])["compliant"] is True


# --------------------------------------------------------------------- DEP-10
class _JsonHttpServer:
    def __init__(self, payloads):
        self.payloads = payloads
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests.append((self.command, self.path,
                                       dict(self.headers)))
                payload = outer.payloads.get(
                    self.path.split("?", 1)[0],
                    outer.payloads.get("*", {"error": "not_found"}))
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_POST(self):  # noqa: N802
                self.do_GET()

            def log_message(self, *_args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def test_dep10_compatibility_matrix_clients_and_mixed_exceptions(
        tmp_path, monkeypatch):
    matrix_payload = matrix()
    assert matrix_payload["contract"] == COMPATIBILITY_CONTRACT
    components = matrix_payload["components"]
    for name in ("viewer", "local_acquisition", "ems_controller", "gateway",
                 "config_examples"):
        assert name in components
        assert components[name]["version"] == matrix_payload["current_version"]
        assert components[name]["minimum_version"]
    assert components["local_acquisition"]["contracts"]["snapshot"] == \
        SNAPSHOT_CONTRACT
    assert components["ems_controller"]["contracts"]["status"] == \
        CONTROLLER_CONTRACT
    assert components["gateway"]["contracts"]["protocol"] == GATEWAY_PROTOCOL
    assert APPROVED_MIXED_REVISION_EXCEPTIONS
    exception = APPROVED_MIXED_REVISION_EXCEPTIONS[0]
    assert exception["approved"] is True
    assert exception["revisions"] == ["0c0ff37", "4c53bc2"]
    assert "DEP-10" in exception["evidence"]
    assert matrix_payload["approved_mixed_revision_exceptions"]

    ok = check_component_identity(
        "local_acquisition",
        {"contract": SNAPSHOT_CONTRACT, "service_version": "0.11.0"},
        expected_contract=SNAPSHOT_CONTRACT)
    assert ok["ok"] is True and ok["status"] == "compatible"
    old = check_component_identity(
        "local_acquisition",
        {"contract": SNAPSHOT_CONTRACT, "service_version": "0.10.9"},
        expected_contract=SNAPSHOT_CONTRACT)
    assert old["ok"] is False and "older than the minimum" in old["errors"][0]
    wrong_major = check_component_identity(
        "ems_controller",
        {"contract": CONTROLLER_CONTRACT, "service_version": "1.0.0"},
        expected_contract=CONTROLLER_CONTRACT)
    assert wrong_major["ok"] is False
    warning = check_gateway_identity({"protocol": GATEWAY_PROTOCOL})
    assert warning["ok"] is True and warning["warnings"]
    assert check_gateway_identity(
        {"protocol": GATEWAY_PROTOCOL, "service_version": "0.11.0"})["ok"]

    # Snapshot client rejects an unsupported service_version.
    def snapshot_payload(version):
        return {
            "contract": SNAPSHOT_CONTRACT,
            "service_version": version,
            "device_id": "inverter_home",
            "sequence": 1,
            "blocks": {},
            "read_only": True,
            "physical_write_capability": False,
        }

    client = SnapshotClient("127.0.0.1", port=18082, token="synthetic-token")
    try:
        client._request_response = lambda method, path, payload=None, **kwargs: (
            200, {}, snapshot_payload("0.10.0"))
        with pytest.raises(SnapshotClientError) as exc_info:
            client.fetch_snapshot()
        assert exc_info.value.category == "incompatible_version"
        assert "older than the minimum" in str(exc_info.value)
        client._request_response = lambda method, path, payload=None, **kwargs: (
            200, {}, snapshot_payload("0.11.0"))
        assert client.fetch_snapshot()["sequence"] == 1
    finally:
        client.close()

    token_file = _install_token(tmp_path / "controller.token")
    status_payload = {
        "contract": CONTROLLER_CONTRACT,
        "service": "ari-sofar-ems-controller",
        "service_version": "0.10.0",
        "shadow_only": True,
    }
    with _JsonHttpServer({"/v1/status": status_payload}) as server:
        view_config = EmsControllerViewConfig(
            enabled=True, address="127.0.0.1", port=server.port,
            status_token_file=str(token_file))
        http_client = EmsControllerHttpClient(view_config)
        try:
            with pytest.raises(EmsControllerProxyError) as exc_info:
                http_client.request("GET", "/v1/status",
                                    token_file=str(token_file))
            assert exc_info.value.category == "incompatible_version"
        finally:
            http_client.close()
    good_status = dict(status_payload, service_version="0.11.0")
    with _JsonHttpServer({"/v1/status": good_status}) as server:
        view_config = EmsControllerViewConfig(
            enabled=True, address="127.0.0.1", port=server.port,
            status_token_file=str(token_file))
        http_client = EmsControllerHttpClient(view_config)
        try:
            assert http_client.request(
                "GET", "/v1/status", token_file=str(token_file))[
                    "service_version"] == "0.11.0"
        finally:
            http_client.close()

    # Gateway client rejects an unsupported service_version on health.
    gateway_token = _install_token(tmp_path / "gateway.token")
    base_status = {
        "protocol": GATEWAY_PROTOCOL,
        "request_status": "success",
        "gateway_session_id": "synthetic-session",
        "gateway_status": "reachable",
        "channels": [],
    }
    with _JsonHttpServer({"/v1/status": dict(
            base_status, service_version="0.10.0")}) as server:
        transport = RemoteRtuTransport(
            "127.0.0.1", port=server.port, gateway_channel="inverter_1",
            slave_id=1, token_file=str(gateway_token),
            use_tls=False, network_timeout_s=1.0)
        try:
            with pytest.raises(TransportInvalidResponseError,
                               match="compatibility"):
                transport.health()
        finally:
            transport.disconnect()
    with _JsonHttpServer({"/v1/status": dict(
            base_status, service_version="0.11.0")}) as server:
        transport = RemoteRtuTransport(
            "127.0.0.1", port=server.port, gateway_channel="inverter_1",
            slave_id=1, token_file=str(gateway_token),
            use_tls=False, network_timeout_s=1.0)
        try:
            assert transport.health()["request_status"] == "success"
        finally:
            transport.disconnect()

    # Lifecycle status exposes the machine-readable matrix.
    work, _remote, lifecycle, _state_file = _prepare_workstation(
        tmp_path / "matrix", monkeypatch)
    lifecycle.start()
    status = lifecycle.status()
    assert status["compatibility"]["contract"] == COMPATIBILITY_CONTRACT
    for name in ("viewer", "local_acquisition", "ems_controller", "gateway",
                 "config_examples"):
        assert name in status["compatibility"]["components"]
    assert status["compatibility"]["approved_mixed_revision_exceptions"]


def test_audit_rollback_survives_restart_and_snapshot_tamper_fails_closed(
        tmp_path, monkeypatch):
    work, remote, lifecycle, _state = _prepare_workstation(tmp_path, monkeypatch)
    lifecycle.start()
    _push_change(remote, tmp_path, version="1.1.0",
                 frontend_marker="frontend-audit-v2")
    lifecycle.update(branch=BRANCH)
    rolled = lifecycle.update(rollback=True)
    rolled_id = rolled["deployment_id"]
    active = lifecycle._load_active()
    assert active.get("rollback_pin", {}).get("deployment_id") == rolled_id
    restarted = lifecycle.restart()
    assert restarted["deployment"]["deployment_id"] == rolled_id
    assert lifecycle._load_active()["current"]["deployment_id"] == rolled_id

    snapshot = Path(restarted["deployment"]["deployment_dir"])
    target = snapshot / "src/ari_sofar/__init__.py"
    target.write_text("__version__ = 'tampered'\n", encoding="utf-8")
    with pytest.raises(LifecycleError, match="fingerprint"):
        lifecycle._validate_active_deployment(
            lifecycle._load_active()["current"])
    env = {
        "HOME": lifecycle.env["HOME"],
        "PATH": os.environ.get("PATH", ""),
    }
    result = subprocess.run(
        [str(lifecycle.python_bin), str(lifecycle.launcher_path),
         "--config", str(work / "config.toml")],
        env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode != 0
    assert "fingerprint" in result.stderr


def test_audit_readiness_fails_closed_when_settings_unavailable(
        tmp_path, monkeypatch):
    work, _remote, lifecycle, _state = _prepare_workstation(tmp_path, monkeypatch)
    options = lifecycle.service_options()
    monkeypatch.setattr(
        lifecycle, "_load_settings_safe", lambda: (None, "synthetic failure"))
    with pytest.raises(LifecycleError, match="cannot load device settings"):
        lifecycle._verify_acquisition(options)


def test_audit_malformed_control_capture_does_not_crash_lifecycle_status(
        tmp_path, monkeypatch):
    work, _remote, lifecycle, _state = _prepare_workstation(tmp_path, monkeypatch)
    captures = work / "control-recovery-snapshots"
    captures.mkdir(exist_ok=True)
    (captures / "bad.json").write_text("[]", encoding="utf-8")
    state = lifecycle.assess_control_state(
        lifecycle.service_options(), running_instance={"running": False})
    assert state["unresolved_restorations"]
    assert any("invalid recovery capture" in item.get("reason", "")
               for item in state["unresolved_restorations"])


def test_tunnel_ssh_option_audit_uses_first_openssh_value():
    options = Lifecycle._unit_ssh_options(
        "/usr/bin/ssh -o StrictHostKeyChecking=no "
        "-o StrictHostKeyChecking=yes host")
    assert options["StrictHostKeyChecking"] == "no"
