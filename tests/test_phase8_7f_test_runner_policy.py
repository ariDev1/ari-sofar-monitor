"""Phase 8.7F scripts/test.sh approval/default/argument policy regressions."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).parents[1]


def _fake_python(tmp_path: Path) -> tuple[Path, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "python-args.log"
    script = tmp_path / "fake-python.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$@\" >> \"$FAKE_PYTHON_LOG\"\n"
        "exit 0\n",
        encoding="utf-8")
    script.chmod(0o700)
    return script, log


def _env(tmp_path: Path, fake_python: Path, log: Path, **extra) -> dict:
    env = os.environ.copy()
    for key in (
            "ARI_COMPONENT_REGRESSION_APPROVED",
            "ARI_COMPONENT_APPROVED",
            "ARI_FULL_REGRESSION_APPROVED", "PYTEST_WORKERS",
            "ARI_FULL_REGRESSION_LOCK_FILE"):
        env.pop(key, None)
    env.update({
        "PYTHON": str(fake_python),
        "FAKE_PYTHON_LOG": str(log),
        "TMPDIR": str(tmp_path),
    })
    env.update({key: str(value) for key, value in extra.items()})
    return env


def _run_runner(tmp_path: Path, *args: str, extra_env: dict | None = None):
    fake_python, log = _fake_python(tmp_path)
    if log.exists():
        log.unlink()
    env = _env(tmp_path, fake_python, log, **(extra_env or {}))
    result = subprocess.run(
        ["bash", "scripts/test.sh", *args], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=15)
    logged = log.read_text() if log.exists() else ""
    return result, logged


def test_component_changed_and_default_require_explicit_approval(tmp_path):
    for index, args in enumerate(((), ("component",), ("changed",))):
        result, logged = _run_runner(tmp_path / f"case-{index}", *args)
        assert result.returncode == 77, (args, result.returncode, result.stderr)
        assert "explicit operator approval" in result.stderr
        assert "ARI_COMPONENT_REGRESSION_APPROVED=1" in result.stderr
        assert logged == "", (args, logged)


def test_component_approval_allows_selector_with_env_or_flag(tmp_path):
    result, logged = _run_runner(
        tmp_path / "env", "component",
        extra_env={"ARI_COMPONENT_REGRESSION_APPROVED": "1"})
    assert result.returncode == 0, result.stderr
    assert "scripts/changed_checks.py" in logged
    assert "--approve-component-regression" not in logged

    result, logged = _run_runner(
        tmp_path / "flag", "changed", "--approve-component-regression",
        "--base", "origin/main")
    assert result.returncode == 0, result.stderr
    assert "scripts/changed_checks.py" in logged
    assert "--approve-component-regression" not in logged
    assert "--base" in logged
    assert "origin/main" in logged


def test_targeted_refuses_empty_arguments_instead_of_running_all_pytest(
        tmp_path):
    for index, args in enumerate((
            ("targeted",), ("targeted", ""), ("targeted", "   "))):
        result, logged = _run_runner(
            tmp_path / f"targeted-{index}", *args)
        assert result.returncode == 2, (args, result.returncode, result.stderr)
        assert "targeted" in result.stderr.lower()
        assert logged == "", (args, logged)

    result, logged = _run_runner(
        tmp_path / "focused-empty", "focused", "")
    assert result.returncode == 2
    assert logged == ""

    result, logged = _run_runner(
        tmp_path / "targeted-valid", "targeted",
        "tests/test_phase8_7f_test_runner_policy.py")
    assert result.returncode == 0, result.stderr
    assert "-m" in logged
    assert "pytest" in logged
    assert "tests/test_phase8_7f_test_runner_policy.py" in logged


def test_focused_without_arguments_uses_targeted_smoke_subset(tmp_path):
    result, logged = _run_runner(tmp_path, "focused")
    assert result.returncode == 0, result.stderr
    assert "pytest" in logged
    assert "tests/test_multidevice_control.py" in logged
