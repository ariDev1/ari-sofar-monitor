"""Focused tests for the risk-based changed-file selector. No external access."""
from __future__ import annotations

import fcntl
import importlib.util
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "changed_checks", ROOT / "scripts/changed_checks.py"
)
assert SPEC and SPEC.loader
changed_checks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(changed_checks)


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def git_repo(path: Path) -> Path:
    path.mkdir()
    git(path, "init")
    git(path, "config", "user.email", "selector-test@example.invalid")
    git(path, "config", "user.name", "Selector Test")
    git(path, "checkout", "-b", "main")
    return path


def test_git_changed_files_covers_staged_unstaged_and_untracked(tmp_path):
    repo = git_repo(tmp_path / "repo")
    for name in ("staged.txt", "unstaged.txt", "base.txt"):
        (repo / name).write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "base")

    (repo / "staged.txt").write_text("staged\n")
    git(repo, "add", "staged.txt")
    (repo / "unstaged.txt").write_text("unstaged\n")
    (repo / "untracked.txt").write_text("untracked\n")
    (repo / "staged-new.txt").write_text("new staged\n")
    git(repo, "add", "staged-new.txt")

    assert changed_checks.git_changed_files(root=repo) == [
        "staged-new.txt",
        "staged.txt",
        "unstaged.txt",
        "untracked.txt",
    ]


def test_git_changed_files_with_base_covers_committed_branch_changes(tmp_path):
    repo = git_repo(tmp_path / "repo")
    (repo / "base.txt").write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "base")

    git(repo, "checkout", "-b", "feature")
    (repo / "committed.txt").write_text("committed on branch\n")
    git(repo, "add", "committed.txt")
    git(repo, "commit", "-m", "branch change")

    # main advances independently; it must not leak into feature validation.
    git(repo, "checkout", "main")
    (repo / "main-only.txt").write_text("main only\n")
    git(repo, "add", "main-only.txt")
    git(repo, "commit", "-m", "main change")
    git(repo, "checkout", "feature")

    (repo / "unstaged.txt").write_text("working tree\n")
    (repo / "untracked.txt").write_text("untracked\n")

    assert changed_checks.git_changed_files(root=repo, base="main") == [
        "committed.txt",
        "unstaged.txt",
        "untracked.txt",
    ]


def test_shared_test_configuration_requires_release_validation():
    for path in (
        "tests/conftest.py",
        "tests/nav_helpers.py",
        "pyproject.toml",
    ):
        selected, full, reasons = changed_checks.select_tests([path])
        assert full is True, (path, selected, reasons)


def test_broad_web_and_architectural_changes_keep_safety_without_release():
    safety = {
        "tests/test_interactive_control.py",
        "tests/test_multidevice_control.py",
        "tests/test_control_recovery.py",
        "tests/test_command_phase5.py",
        "tests/test_command_phase6.py",
        "tests/test_unbalanced_support_physical.py",
        "tests/test_authorization_integration.py",
        "tests/test_authorization_template.py",
        "tests/test_modbus_rtu.py",
        "tests/test_remote_rtu.py",
    }
    for path in (
        "src/ari_sofar/web/application.py",
        "src/ari_sofar/web/routes.py",
        "src/ari_sofar/web/queries.py",
        "src/ari_sofar/web/snapshot_views.py",
        "src/ari_sofar/storage.py",
        "src/ari_sofar/acquisition.py",
        "src/ari_sofar/local_acquisition/recorder.py",
        "src/ari_sofar/transport/shared_snapshot.py",
        "src/ari_sofar/gateway/server.py",
        "src/ari_sofar/ems/runtime.py",
    ):
        selected, full, reasons = changed_checks.select_tests([path])
        assert full is False, (path, reasons)
        assert safety <= selected, (path, safety - selected)
        assert all("browser" not in Path(item).name for item in selected)
    selected, full, reasons = changed_checks.select_tests(
        ["src/ari_sofar/web/routes.py"])
    assert full is False, reasons
    assert {
        "tests/test_web.py",
        "tests/test_v092_architecture.py",
        "tests/test_shared_acquisition.py",
        "tests/test_ram_first_storage.py",
    } <= selected


def test_frontend_ram_first_changes_select_affected_browser_component():
    for path in (
        "src/ari_sofar/web/frontend/js/history.js",
        "src/ari_sofar/web/frontend/js/history-config.js",
        "src/ari_sofar/web/frontend/js/measurements.js",
        "src/ari_sofar/web/frontend/js/storage.js",
    ):
        selected, full, reasons = changed_checks.select_tests([path])
        assert full is False, (path, reasons)
        assert "tests/test_battery_history_browser.py" in selected, path
        assert all("browser" in Path(item).name or
                   item == "tests/test_frontend_modules.py" for item in selected)


def test_physical_control_changes_keep_safety_coverage():
    safety = {
        "tests/test_interactive_control.py",
        "tests/test_multidevice_control.py",
        "tests/test_control_recovery.py",
        "tests/test_command_phase5.py",
        "tests/test_command_phase6.py",
        "tests/test_unbalanced_support_physical.py",
        "tests/test_authorization_integration.py",
        "tests/test_authorization_template.py",
        "tests/test_modbus_rtu.py",
        "tests/test_remote_rtu.py",
    }
    for path in (
        "src/ari_sofar/control/interactive.py",
        "src/ari_sofar/control/capabilities.py",
        "src/ari_sofar/command/recovery.py",
        "src/ari_sofar/command/unbalanced_support.py",
    ):
        selected, full, reasons = changed_checks.select_tests([path])
        assert full is False, (path, reasons)
        assert safety <= selected, (path, safety - selected)
        assert all("browser" not in Path(item).name for item in selected)

    selected, full, _ = changed_checks.select_tests(["src/ari_sofar/gateway/server.py"])
    assert full is False
    assert {
        "tests/test_remote_rtu.py",
        "tests/test_unbalanced_support_physical.py",
        "tests/test_authorization_integration.py",
        "tests/test_command_phase6.py",
        "tests/test_peak_shaving_mode4_gateway_bench.py",
    } <= selected


def test_base_argument_is_parsed():
    assert changed_checks.parse_args(["--base", "origin/main"]).base == "origin/main"
    assert changed_checks.parse_args([]).base is None


def _runner_env(tmp_path, **extra):
    env = os.environ.copy()
    for key in ("ARI_FULL_REGRESSION_APPROVED", "PYTEST_WORKERS",
                "ARI_FULL_REGRESSION_LOCK_FILE", "PYTHON"):
        env.pop(key, None)
    env["TMPDIR"] = str(tmp_path)
    env.update({key: str(value) for key, value in extra.items()})
    return env


def test_release_requires_explicit_operator_approval(tmp_path):
    result = subprocess.run(
        ["bash", "scripts/test.sh", "release"], cwd=ROOT,
        env=_runner_env(tmp_path), capture_output=True, text=True, timeout=15)
    assert result.returncode == 77
    assert "explicit operator approval" in result.stderr
    assert "ARI_FULL_REGRESSION_APPROVED=1" in result.stderr


def test_release_refuses_excessive_or_ad_hoc_parallel_workers(tmp_path):
    env = _runner_env(tmp_path, ARI_FULL_REGRESSION_APPROVED="1",
                      PYTEST_WORKERS="99")
    result = subprocess.run(
        ["bash", "scripts/test.sh", "release"], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 2
    assert "capped at 4" in result.stderr
    env = _runner_env(tmp_path, ARI_FULL_REGRESSION_APPROVED="1")
    result = subprocess.run(
        ["bash", "scripts/test.sh", "release", "-n", "99"], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 2
    assert "controlled by PYTEST_WORKERS" in result.stderr


def test_release_prevents_concurrent_full_regression(tmp_path):
    lock_path = tmp_path / "full-regression.lock"
    with lock_path.open("w") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = _runner_env(
            tmp_path, ARI_FULL_REGRESSION_APPROVED="1",
            ARI_FULL_REGRESSION_LOCK_FILE=str(lock_path))
        result = subprocess.run(
            ["bash", "scripts/test.sh", "release"], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=15)
    assert result.returncode == 75
    assert "already active" in result.stderr


def test_runner_declares_pytest_xdist_development_dependency():
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert "pytest-xdist>=3,<4" in pyproject
    result = subprocess.run(
        [str(ROOT / ".venv/bin/python"), "-c", "import xdist"],
        cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
