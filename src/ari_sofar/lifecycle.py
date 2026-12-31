"""Unified application lifecycle management for workstation deployments.

The shell entry points in the repository root all delegate here.  Routine
startup never installs packages; updates prepare an immutable deployment
snapshot from an exact Git revision, validate it, and only then stop, activate,
start and verify the application.  The running backend and frontend therefore
always belong to the same deployment snapshot even if the repository working
tree changes underneath the running process.

This module intentionally uses only the standard library at import time so it
can also run before an isolated virtual environment has been created.
"""
from __future__ import annotations

import base64
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import uuid

from .config_files import (ConfigInitializationError, STANDARD_CONFIG_FILES,
                           initialize_config_file, provision_owner_only_token)
from .storage_support import (ReadOnlySqliteUnavailable, database_identity,
                              open_sqlite_readonly)
from .revision import RUNTIME_IDENTITY_CONTRACT
from .private_fs import (audit_permissions, remediate_permissions,
                         private_paths_for_config, secure_private_file)

SERVICE_NAME = "ari-sofar-monitor.service"
TUNNEL_UNIT_DEFAULT = "ari-sofar-tunnel.service"
SNAPSHOT_TUNNEL_UNIT = "ari-sofar-snapshot-tunnel.service"
CONTROLLER_TUNNEL_UNIT = "ari-sofar-controller-tunnel.service"
MANAGED_MARKER = "# Managed by ari-sofar-monitor lifecycle"
DEPLOYMENT_CONTRACT = "ari_sofar_deployment_v1"
ACTIVE_CONTRACT = "ari_sofar_active_deployment_v1"
LAUNCHER_CONTRACT = "ari_sofar_deployment_launcher_v1"
DEPENDENCIES_CONTRACT = "ari_sofar_dependencies_v1"
PRUNE_CONTRACT = "ari_sofar_deployment_prune_v1"
RUNTIME_PATHS = ("pyproject.toml", "src/ari_sofar", "registers",
                 "requirements.lock")
DEFAULT_EXTRAS = ("solarman", "rtu", "gateway")
SYSTEMD_STOP_TIMEOUT_S = 30.0
STOP_TIMEOUT_MARGIN_S = 10.0
TUNNEL_REQUIRED_SSH_OPTIONS = {
    "StrictHostKeyChecking": "yes",
    "BatchMode": "yes",
    "ExitOnForwardFailure": "yes",
    "ServerAliveInterval": "10",
    "ServerAliveCountMax": "2",
    "ConnectTimeout": "10",
}


class LifecycleError(RuntimeError):
    """An operator-actionable lifecycle refusal or failure."""


@dataclass(frozen=True)
class ServiceOptions:
    host: str = "127.0.0.1"
    port: int = 8788
    ems_config: str | None = None
    auto_start: bool | None = None
    auto_start_explicit: bool = False
    branch: str | None = None
    tunnel_unit: str = TUNNEL_UNIT_DEFAULT

    @property
    def connect_host(self) -> str:
        if self.host in ("0.0.0.0", ""):
            return "127.0.0.1"
        if self.host == "::":
            return "::1"
        return self.host

    @property
    def url(self) -> str:
        host = self.host
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}/"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json(path: Path, payload) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                     dir=str(path.parent))
    temp = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, 0o600)
    finally:
        if temp.exists():
            temp.unlink()


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _run_command(command, *, cwd=None, env=None, timeout=60.0):
    try:
        return subprocess.run(
            command, cwd=str(cwd) if cwd else None,
            env=dict(env) if env else None,
            capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        class Result:
            returncode = 127
            stdout = ""
            stderr = str(exc)
        return Result()


def _atomic_text(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                     dir=str(path.parent))
    temp = Path(temp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, mode)
    finally:
        if temp.exists():
            temp.unlink()


def _version_from_pyproject(path: Path) -> str | None:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        version = data.get("project", {}).get("version")
        return str(version) if version else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _schema_from_storage(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"^SCHEMA_VERSION\s*=\s*(\d+)", text, re.MULTILINE)
    return int(match.group(1)) if match else None


def _pyproject_document(pyproject_path: Path) -> dict:
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LifecycleError(f"Cannot read {pyproject_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LifecycleError("pyproject.toml must be a TOML table")
    return data


def _dependency_spec(pyproject_path: Path) -> tuple[str, list[str]]:
    data = _pyproject_document(pyproject_path)
    project = data.get("project") or {}
    if not isinstance(project, dict):
        raise LifecycleError("pyproject.toml has no [project] table")
    requirements = list(project.get("dependencies") or [])
    optional = project.get("optional-dependencies") or {}
    for extra in DEFAULT_EXTRAS:
        values = optional.get(extra) if isinstance(optional, dict) else None
        for item in values or ():
            if item not in requirements:
                requirements.append(item)
    requirements = sorted(dict.fromkeys(str(item) for item in requirements))
    tool = data.get("tool") if isinstance(data.get("tool"), dict) else {}
    setuptools = tool.get("setuptools") if isinstance(
        tool.get("setuptools"), dict) else {}
    # Project version, packaging metadata, console scripts and build backend
    # are part of the reproducible dependency specification: a version-only
    # or packaging change requires reinstalling project metadata (DEP-04).
    lock_candidate = pyproject_path.parent / "requirements.lock"
    if not lock_candidate.is_file() and pyproject_path.name == ".sofar-pyproject":
        # Legacy venv pyproject marker mirrors the repository root lock.
        root_lock = pyproject_path.parent.parent / "requirements.lock"
        if root_lock.is_file():
            lock_candidate = root_lock
    lock_digest = None
    if lock_candidate.is_file():
        try:
            lock_digest = hashlib.sha256(lock_candidate.read_bytes()).hexdigest()
        except OSError as exc:
            raise LifecycleError(
                f"Cannot read dependency lock {lock_candidate}: {exc}") from exc
    payload = {
        "project_name": project.get("name"),
        "project_version": project.get("version"),
        "requires_python": project.get("requires-python"),
        "dependencies": requirements,
        "extras": list(DEFAULT_EXTRAS),
        "optional_dependencies": {
            extra: list((optional.get(extra) if isinstance(optional, dict)
                         else None) or ())
            for extra in DEFAULT_EXTRAS
        },
        "scripts": project.get("scripts") or {},
        "build_system": data.get("build-system") or {},
        "tool_setuptools": setuptools,
        "requirements_lock_sha256": lock_digest,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return digest, requirements


def _exact_requirement_pins(requirements) -> dict[str, str]:
    pins: dict[str, str] = {}
    for raw in requirements or ():
        text = str(raw).strip()
        match = re.match(
            r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*==\s*([^\s;]+)", text)
        if match:
            name = match.group(1).lower().replace("_", "-")
            pins[name] = match.group(2).strip()
    return pins


def _normalize_dist_name(name: str) -> str:
    return str(name).strip().lower().replace("_", "-")


def _parse_version_tuple(value: str | None):
    if not value:
        return None
    match = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(value).strip())
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def _python_requirement_satisfied(version: str | None, spec: str | None) -> bool:
    if not spec or not str(spec).strip():
        return True
    current = _parse_version_tuple(version)
    if current is None:
        return False
    for clause in str(spec).split(","):
        clause = clause.strip()
        if not clause:
            continue
        match = re.match(r"^(>=|<=|==|!=|>|<)\s*([0-9]+(?:\.[0-9]+)*)", clause)
        if not match:
            # Unsupported/unparseable requirement must fail closed.
            return False
        operator, target = match.group(1), _parse_version_tuple(match.group(2))
        if target is None:
            return False
        width = max(len(current), len(target))
        left = current + (0,) * (width - len(current))
        right = target + (0,) * (width - len(target))
        if operator == ">=" and not left >= right:
            return False
        if operator == "<=" and not left <= right:
            return False
        if operator == "==" and not left == right:
            return False
        if operator == "!=" and not left != right:
            return False
        if operator == ">" and not left > right:
            return False
        if operator == "<" and not left < right:
            return False
    return True


def _lockfile_info(pyproject_path: Path) -> tuple[Path | None, dict[str, str], str | None]:
    candidate = pyproject_path.parent / "requirements.lock"
    if not candidate.is_file():
        return None, {}, None
    try:
        raw = candidate.read_bytes()
    except OSError as exc:
        raise LifecycleError(f"Cannot read dependency lock {candidate}: {exc}") from exc
    pins: dict[str, str] = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        text = line.split("#", 1)[0].strip()
        if not text or text.startswith("-"):
            continue
        text = text.split(" --hash", 1)[0].strip()
        match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;]+)", text)
        if match:
            pins[_normalize_dist_name(match.group(1))] = match.group(2).strip()
    return candidate, pins, hashlib.sha256(raw).hexdigest()


class Lifecycle:
    def __init__(self, root, *, config_path=None, state_dir=None,
                 systemctl_bin=None, python_bin=None, env=None,
                 sleep=time.sleep):
        self.root = Path(os.path.expandvars(str(root))).expanduser().resolve()
        self.env = dict(os.environ if env is None else env)
        self.env.setdefault("PATH", os.environ.get("PATH", ""))
        configured = config_path or self.env.get("ARI_SOFAR_CONFIG")
        self.config_path = (Path(os.path.expandvars(str(configured))).expanduser().resolve()
                            if configured else self.root / "config.toml")
        state_override = state_dir or self.env.get("ARI_SOFAR_STATE_DIR")
        self.state_dir = (Path(os.path.expandvars(str(state_override))).expanduser().resolve()
                          if state_override else self.root / ".ari-sofar-runtime")
        self.systemctl_bin = (systemctl_bin
                              or self.env.get("ARI_SOFAR_SYSTEMCTL")
                              or shutil.which("systemctl"))
        self.python_bin = Path(
            python_bin or self.env.get("ARI_SOFAR_PYTHON")
            or self.root / ".venv" / "bin" / "python")
        self.sleep = sleep
        self.start_timeout = float(self.env.get("ARI_SOFAR_START_TIMEOUT", "25"))
        self.systemd_stop_timeout = SYSTEMD_STOP_TIMEOUT_S
        self.stop_timeout = float(self.env.get(
            "ARI_SOFAR_STOP_TIMEOUT",
            str(self.systemd_stop_timeout + STOP_TIMEOUT_MARGIN_S)))

    # ------------------------------------------------------------------ state
    @property
    def deployments_dir(self) -> Path:
        return self.state_dir / "deployments"

    @property
    def active_path(self) -> Path:
        return self.state_dir / "active.json"

    @property
    def lock_path(self) -> Path:
        return self.state_dir / "lifecycle.lock"

    @contextlib.contextmanager
    def operation_lock(self):
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _base_env(self) -> dict:
        env = dict(self.env)
        src = str(self.root / "src")
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
        env.setdefault("ARI_SOFAR_STATE_DIR", str(self.state_dir))
        return env

    def _load_active(self) -> dict:
        data = _read_json(self.active_path, {})
        if not isinstance(data, dict) or data.get("contract") != ACTIVE_CONTRACT:
            return {"contract": ACTIVE_CONTRACT, "current": None, "previous": None}
        current = data.get("current")
        previous = data.get("previous")
        if not isinstance(current, dict):
            current = None
        if not isinstance(previous, dict):
            previous = None
        rollback_pin = data.get("rollback_pin")
        if not isinstance(rollback_pin, dict):
            rollback_pin = None
        return {"contract": ACTIVE_CONTRACT, "current": current,
                "previous": previous, "rollback_pin": rollback_pin,
                "updated_at": data.get("updated_at")}

    def _deployment_dir(self, deployment: dict | None) -> Path | None:
        if not deployment:
            return None
        raw = deployment.get("deployment_dir")
        if not raw:
            return None
        path = Path(raw)
        return path if path.is_dir() else None

    @property
    def launcher_path(self) -> Path:
        return self.state_dir / "launcher.py"

    @staticmethod
    def _launcher_content() -> str:
        return f'''#!/usr/bin/env python3
"""Immutable ARI SOFAR deployment launcher.

Stable state-owned wrapper generated by ari_sofar.lifecycle.  It resolves the
active immutable deployment manifest, validates the snapshot path/contract,
sets PYTHONPATH to the snapshot src directory ONLY (dropping any inherited
PYTHONPATH) and execs the snapshot application.  It never imports from the
mutable repository working tree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

LAUNCHER_CONTRACT = "{LAUNCHER_CONTRACT}"
DEPLOYMENT_CONTRACT = "{DEPLOYMENT_CONTRACT}"
ACTIVE_CONTRACT = "{ACTIVE_CONTRACT}"
RUNTIME_PATHS = ("pyproject.toml", "src/ari_sofar", "registers",
                 "requirements.lock")


def _fingerprint(base: Path) -> str:
    digest = hashlib.sha256()
    for relative in RUNTIME_PATHS:
        candidate = base / relative
        if candidate.is_file():
            paths = [candidate]
        elif candidate.is_dir():
            paths = sorted(
                path for path in candidate.rglob("*")
                if path.is_file() and "__pycache__" not in path.parts
                and path.suffix not in (".pyc", ".pyo"))
        else:
            paths = []
        for path in paths:
            rel = path.relative_to(base).as_posix()
            digest.update(rel.encode("utf-8") + b"\\0")
            digest.update(path.read_bytes())
            digest.update(b"\\0")
    return digest.hexdigest()


def _fail(message: str) -> "NoReturn":
    print(f"ari-sofar launcher: {{message}}", file=sys.stderr)
    raise SystemExit(2)


def _read_json(path: Path, label: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _fail(f"cannot read {{label}} {{path}}: {{exc}}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ari-sofar-launcher")
    parser.add_argument("--root")
    parser.add_argument("--config", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default="8788")
    parser.add_argument("--ems-config")
    args = parser.parse_args(argv)
    state_dir = Path(__file__).resolve().parent
    deployments = (state_dir / "deployments").resolve()
    active_path = state_dir / "active.json"
    active = _read_json(active_path, "active deployment pointer")
    if not isinstance(active, dict) or active.get("contract") != ACTIVE_CONTRACT:
        _fail(f"active deployment pointer {{active_path}} has an invalid contract")
    manifest = active.get("current")
    if not isinstance(manifest, dict) or manifest.get("contract") != DEPLOYMENT_CONTRACT:
        _fail("active deployment manifest is missing or has an invalid contract")
    deployment_dir = Path(str(manifest.get("deployment_dir") or "")).resolve()
    try:
        deployment_dir.relative_to(deployments)
    except ValueError:
        _fail(f"deployment snapshot escapes deployments directory: {{deployment_dir}}")
    if not deployment_dir.is_dir():
        _fail(f"active deployment snapshot directory is missing: {{deployment_dir}}")
    release = _read_json(deployment_dir / "release.json", "deployment manifest")
    if not isinstance(release, dict) or release.get("contract") != DEPLOYMENT_CONTRACT:
        _fail("snapshot release.json contract mismatch")
    if release.get("deployment_id") != manifest.get("deployment_id") or \
            release.get("deployment_dir") != manifest.get("deployment_dir"):
        _fail("snapshot release.json does not match active deployment")
    if not (deployment_dir / "src" / "ari_sofar" / "__init__.py").is_file():
        _fail("deployment snapshot is missing the ari_sofar package")
    if not (deployment_dir / "src" / "ari_sofar" / "web" / "frontend" / "index.html").is_file():
        _fail("deployment snapshot is missing frontend assets")
    expected_launcher = manifest.get("launcher_sha256")
    if expected_launcher:
        try:
            actual_launcher = hashlib.sha256(
                Path(__file__).resolve().read_bytes()).hexdigest()
        except OSError as exc:
            _fail(f"cannot verify launcher hash: {{exc}}")
        if actual_launcher != expected_launcher:
            _fail("launcher hash does not match active deployment manifest")
    expected_fingerprint = manifest.get("source_fingerprint")
    try:
        actual_fingerprint = _fingerprint(deployment_dir)
    except OSError as exc:
        _fail(f"cannot fingerprint deployment snapshot: {{exc}}")
    if not isinstance(expected_fingerprint, str) or \
            actual_fingerprint != expected_fingerprint:
        _fail("deployment snapshot fingerprint does not match active deployment manifest")
    environment = manifest.get("environment") if isinstance(
        manifest.get("environment"), dict) else {{}}
    python_exec = str(environment.get("python") or sys.executable)
    if not Path(python_exec).is_file():
        _fail(f"deployment runtime interpreter is missing: {{python_exec}}")
    env = {{key: value for key, value in os.environ.items()
            if key != "PYTHONPATH"}}
    env["PYTHONPATH"] = str(deployment_dir / "src")
    env["ARI_SOFAR_DEPLOYMENT_MANIFEST"] = str(deployment_dir / "release.json")
    env["ARI_SOFAR_DEPLOYMENT_ROOT"] = str(deployment_dir)
    env["ARI_SOFAR_STATE_DIR"] = str(state_dir)
    env["ARI_SOFAR_LAUNCHER_PATH"] = str(Path(__file__).resolve())
    env["ARI_SOFAR_LAUNCHER_CONTRACT"] = LAUNCHER_CONTRACT
    try:
        os.chdir(deployment_dir)
    except OSError as exc:
        _fail(f"cannot enter deployment snapshot directory: {{exc}}")
    command = [
        python_exec, "-m", "ari_sofar.cli", "--config", str(args.config),
        "serve", "--host", str(args.host), "--port", str(args.port),
    ]
    if args.ems_config:
        command.extend(["--ems-config", str(args.ems_config)])
    os.execve(python_exec, command, env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

    def _ensure_launcher(self) -> dict:
        content = self._launcher_content()
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        path = self.launcher_path
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        existing = None
        try:
            existing = path.read_text(encoding="utf-8")
        except OSError:
            existing = None
        if existing != content:
            _atomic_text(path, content, 0o700)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        return {
            "contract": LAUNCHER_CONTRACT,
            "path": str(path),
            "sha256": digest,
        }

    def _validate_active_deployment(self, manifest: dict | None) -> Path:
        if not isinstance(manifest, dict) or \
                manifest.get("contract") != DEPLOYMENT_CONTRACT:
            raise LifecycleError(
                "No valid active deployment manifest is available. Run "
                "./start-sofar-monitor.sh first.")
        directory = self._deployment_dir(manifest)
        if directory is None:
            raise LifecycleError(
                "Active deployment snapshot directory is missing: "
                f"{manifest.get('deployment_dir')}")
        resolved = directory.resolve()
        try:
            resolved.relative_to(self.deployments_dir.resolve())
        except ValueError as exc:
            raise LifecycleError(
                "Active deployment snapshot path escapes the deployments "
                f"directory: {resolved}") from exc
        release = _read_json(resolved / "release.json")
        if not isinstance(release, dict) or \
                release.get("contract") != DEPLOYMENT_CONTRACT or \
                release.get("deployment_id") != manifest.get("deployment_id"):
            raise LifecycleError(
                "Active deployment release.json is missing or does not match "
                "the active pointer")
        required = (
            resolved / "src" / "ari_sofar" / "__init__.py",
            resolved / "src" / "ari_sofar" / "web" / "frontend" / "index.html",
            resolved / "pyproject.toml",
        )
        if any(not path.is_file() for path in required):
            raise LifecycleError(
                f"Active deployment snapshot is incomplete: {resolved}")
        launcher = self._ensure_launcher()
        expected_hash = manifest.get("launcher_sha256")
        if not expected_hash:
            raise LifecycleError(
                "Active deployment manifest is missing the launcher binding; "
                "restart/deploy is required")
        if expected_hash != launcher["sha256"]:
            raise LifecycleError(
                "Active deployment launcher hash does not match the stable "
                "state-owned launcher; refusing to execute an unverified mix")
        expected_fp = manifest.get("source_fingerprint")
        try:
            actual_fp = self._fingerprint(resolved)
        except OSError as exc:
            raise LifecycleError(
                f"Active deployment snapshot cannot be fingerprinted: {exc}") from exc
        if not isinstance(expected_fp, str) or actual_fp != expected_fp:
            raise LifecycleError(
                "Active deployment snapshot fingerprint does not match its "
                "manifest; refusing to execute modified snapshot contents")
        return resolved

    def _launcher_env(self) -> dict:
        env = dict(self.env)
        env.pop("PYTHONPATH", None)
        # Bound glibc per-thread allocator arenas for the multi-threaded Viewer;
        # Phase 10 evidence showed lower retained RSS under serialization load.
        env.setdefault("MALLOC_ARENA_MAX", "2")
        env["ARI_SOFAR_STATE_DIR"] = str(self.state_dir)
        return env

    def _activate_deployment(self, manifest: dict) -> None:
        active = self._load_active()
        old = active.get("current")
        previous = old if old and old.get("deployment_id") != manifest.get("deployment_id") \
            else active.get("previous")
        payload = {
            "contract": ACTIVE_CONTRACT,
            "current": manifest,
            "previous": previous,
            "updated_at": _utc_now(),
        }
        try:
            _safe_json(self.active_path, payload)
        except OSError as exc:
            raise LifecycleError(
                f"Cannot activate deployment pointer {self.active_path}: {exc}") from exc

    def _restore_previous_deployment(self, previous: dict | None, *,
                                     keep_current_as_previous: bool = True,
                                     fallback_previous: dict | None = None,
                                     pin_rollback: bool = False) -> bool:
        if not previous or not self._deployment_dir(previous):
            return False
        if not self._rollback_schema_compatible(previous):
            return False
        active = self._load_active()
        if keep_current_as_previous:
            new_previous = active.get("current")
        else:
            new_previous = fallback_previous
        payload = {
            "contract": ACTIVE_CONTRACT,
            "current": previous,
            "previous": new_previous,
            "updated_at": _utc_now(),
        }
        if pin_rollback:
            payload["rollback_pin"] = {
                "deployment_id": previous.get("deployment_id"),
                "revision": previous.get("revision"),
                "pinned_at": _utc_now(),
            }
        try:
            _safe_json(self.active_path, payload)
        except OSError as exc:
            raise LifecycleError(
                f"Cannot restore deployment pointer {self.active_path}: {exc}") from exc
        return True

    # ---------------------------------------------------------- configuration
    def _raw_config(self) -> dict:
        if not self.config_path.is_file():
            raise LifecycleError(
                f"Missing private configuration {self.config_path}. Run "
                "./install-sofar-monitor.sh (or ./update-sofar-monitor.sh --install) "
                "to initialize missing configuration files from the sanitized example, "
                "then edit the local addresses/paths. Existing files are never overwritten.")
        try:
            data = tomllib.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LifecycleError(
                f"Cannot read configuration {self.config_path}: {exc}. Fix the "
                "TOML syntax/values (compare with config.example.toml); existing "
                "configuration files are never overwritten.") from exc
        return data if isinstance(data, dict) else {}

    def _template_search_dirs(self, config_path: Path | None = None) -> list[str]:
        candidates = [self.root, self.config_path.parent]
        if config_path is not None:
            candidates.insert(0, config_path.parent)
        candidates.append(Path(__file__).resolve().parents[2])
        result = []
        seen = set()
        for item in candidates:
            key = str(Path(item).expanduser().resolve())
            if key not in seen:
                seen.add(key)
                result.append(key)
        return result

    def initialize_config_files(self, *, config_path=None, viewer_only=False,
                                include_standard=False) -> list[dict]:
        """Initialize missing private configs from examples without overwriting."""
        target_config = (Path(config_path).expanduser()
                         if config_path is not None else self.config_path)
        search = self._template_search_dirs(target_config)
        results = []
        try:
            main = initialize_config_file(
                target_config,
                example=("config.viewer.example.toml"
                         if viewer_only else None),
                default_example="config.example.toml",
                search_dirs=search)
        except ConfigInitializationError as exc:
            raise LifecycleError(str(exc)) from exc
        results.append(main)
        if include_standard:
            for name in STANDARD_CONFIG_FILES:
                if name == "config.toml":
                    continue
                try:
                    item = initialize_config_file(
                        target_config.parent / name,
                        search_dirs=search, missing_ok=True)
                except ConfigInitializationError as exc:
                    raise LifecycleError(str(exc)) from exc
                results.append(item)
        # A configured service EMS file (commonly config.ems.toml) is
        # initialized from the sanitized disabled EMS example when missing.
        if target_config.is_file():
            try:
                raw = tomllib.loads(target_config.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            service = raw.get("service") if isinstance(raw, dict) else None
            ems_raw = service.get("ems_config") if isinstance(service, dict) else None
            if isinstance(ems_raw, str) and ems_raw.strip():
                ems_path = Path(os.path.expandvars(ems_raw.strip())).expanduser()
                if not ems_path.is_absolute():
                    ems_path = target_config.parent / ems_path
                ems_path = ems_path.resolve(strict=False)
                known_paths = {Path(item["path"]).resolve(strict=False)
                               for item in results if item.get("created") is not None}
                if ems_path not in known_paths:
                    try:
                        item = initialize_config_file(
                            ems_path,
                            default_example="config.ems.example.toml",
                            search_dirs=search)
                    except ConfigInitializationError as exc:
                        raise LifecycleError(str(exc)) from exc
                    results.append(item)
        return results

    def provision_token(self, output, *, token_text=None,
                        replace: bool = False) -> dict:
        """Provision an owner-only bearer token file without exposing it."""
        try:
            return provision_owner_only_token(
                output, token_text=token_text, replace=replace)
        except ConfigInitializationError as exc:
            raise LifecycleError(str(exc)) from exc

    def _validate_tunnel_target(self, value: str, label: str) -> str:
        import re as _re
        if not isinstance(value, str) or not value.strip():
            raise LifecycleError(f"{label} must be a non-empty value")
        value = value.strip()
        if not _re.match(r"^[A-Za-z0-9._:@%\-\[\]]+$", value):
            raise LifecycleError(
                f"{label} contains unsupported characters: {value!r}")
        return value

    def ensure_tunnel_unit(self, unit_name: str, *, ssh_host: str,
                           ssh_user: str | None = None,
                           ssh_identity: str | None = None,
                           local_port: int = 18082,
                           remote_port: int | None = None,
                           remote_address: str = "127.0.0.1",
                           enable: bool = False) -> dict:
        """Create/reconcile a hardened authenticated SSH tunnel user unit."""
        if not isinstance(unit_name, str) or not unit_name.endswith(".service") \
                or "/" in unit_name or not unit_name.strip():
            raise LifecycleError("Tunnel unit name must be a basename ending in .service")
        host = self._validate_tunnel_target(ssh_host, "ssh_host")
        user = (self._validate_tunnel_target(ssh_user, "ssh_user")
                if ssh_user else None)
        remote_address = self._validate_tunnel_target(
            remote_address, "remote_address")
        for label, port in (("local_port", local_port),
                            ("remote_port", remote_port if remote_port is not None
                             else local_port)):
            if isinstance(port, bool) or not isinstance(port, int) or \
                    not 1 <= port <= 65535:
                raise LifecycleError(f"{label} must be an integer 1..65535")
        remote_port = local_port if remote_port is None else remote_port
        identity_path = None
        if ssh_identity:
            identity_path = Path(os.path.expandvars(str(ssh_identity))).expanduser()
            if not identity_path.is_file():
                raise LifecycleError(
                    f"SSH identity file does not exist: {identity_path}. "
                    "Create a dedicated key (ssh-keygen -t ed25519) or omit "
                    "--ssh-identity to use the dedicated viewer key path.")
            identity_path = identity_path.resolve()
        else:
            # Dedicated per-role viewer key instead of the operator's shared
            # default SSH identity.  It is created during documented viewer
            # setup; --check does not require private key contents.
            identity_path = (Path(self.env.get("HOME") or Path.home()) /
                             ".ssh" / "id_ed25519_ari_viewer")
        known_hosts = (Path(self.env.get("HOME") or Path.home()) /
                       ".ssh" / "known_hosts")
        target = f"{user}@{host}" if user else host
        ssh_command = [
            "/usr/bin/ssh", "-N",
            "-i", str(identity_path),
            "-o", f"UserKnownHostsFile={known_hosts}",
            "-L", f"127.0.0.1:{local_port}:{remote_address}:{remote_port}",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "TCPKeepAlive=yes",
            "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=2",
            "-o", "ConnectTimeout=10",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            target,
        ]
        executable = " ".join(shlex.quote(item) for item in ssh_command)
        lines = [
            MANAGED_MARKER + " (SSH tunnel)",
            "[Unit]",
            f"Description=ARI SOFAR authenticated SSH tunnel ({unit_name})",
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "Type=simple",
            "UMask=0077",
            "NoNewPrivileges=yes",
            f"ExecStart={executable}",
            "Restart=always",
            "RestartSec=5",
            "TimeoutStopSec=10",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
        unit_path = self._unit_path().parent / unit_name
        desired = "\n".join(lines)
        existing = (unit_path.read_text(encoding="utf-8")
                    if unit_path.is_file() else None)
        changed = existing != desired
        if changed:
            if existing is not None and MANAGED_MARKER not in existing:
                backup_dir = self.state_dir / "backups"
                backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                backup = backup_dir / (
                    f"{unit_name}."
                    f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.bak")
                _atomic_text(backup, existing, 0o600)
            _atomic_text(unit_path, desired, 0o644)
            if self.systemd_available():
                result = self._systemctl("daemon-reload", timeout=10)
                if result.returncode != 0:
                    raise LifecycleError(
                        "systemctl daemon-reload failed: " +
                        (result.stderr.strip() or result.stdout.strip()))
        if enable and self.systemd_available():
            result = self._systemctl("enable", unit_name, timeout=10)
            if result.returncode != 0:
                raise LifecycleError(
                    f"systemctl enable {unit_name} failed: " +
                    (result.stderr.strip() or result.stdout.strip()))
        return {
            "unit": unit_name,
            "path": str(unit_path),
            "created": existing is None,
            "changed": changed,
            "local_port": local_port,
            "remote": f"{remote_address}:{remote_port}",
            "enabled": bool(enable),
        }

    def setup_viewer_tunnels(self, ssh_host: str, *, ssh_user: str | None = None,
                             ssh_identity: str | None = None,
                             snapshot_local_port: int = 18082,
                             snapshot_remote_port: int = 18082,
                             controller_tunnel: bool = False,
                             controller_local_port: int = 18090,
                             controller_remote_port: int = 18090,
                             enable: bool = False) -> list[dict]:
        units = [self.ensure_tunnel_unit(
            "ari-sofar-snapshot-tunnel.service",
            ssh_host=ssh_host, ssh_user=ssh_user, ssh_identity=ssh_identity,
            local_port=snapshot_local_port,
            remote_port=snapshot_remote_port, enable=enable)]
        if controller_tunnel:
            units.append(self.ensure_tunnel_unit(
                "ari-sofar-controller-tunnel.service",
                ssh_host=ssh_host, ssh_user=ssh_user, ssh_identity=ssh_identity,
                local_port=controller_local_port,
                remote_port=controller_remote_port, enable=enable))
        return units

    def _configured_ready_devices(self, settings):
        from ari_sofar.devices import (active_communication_interface,
                                       device_has_active_interface)
        result = []
        for device in settings.devices:
            if not device.enabled or not device_has_active_interface(device):
                continue
            interface = active_communication_interface(device)
            if interface is None:
                continue
            if not interface.address or interface.address == "SET_LOCALLY":
                continue
            result.append((device, interface))
        return result

    def validate_configuration(self, options: ServiceOptions | None = None, *,
                               require_ready: bool = True,
                               manifest: dict | None = None) -> dict:
        """Validate configuration and static credentials before starting."""
        try:
            from ari_sofar.devices import load_settings
        except Exception as exc:  # pragma: no cover - import environment failure
            raise LifecycleError(
                f"Cannot import configuration support: {exc}") from exc
        try:
            settings = load_settings(self.config_path)
        except (OSError, ValueError) as exc:
            raise LifecycleError(
                f"Invalid configuration {self.config_path}: {exc}. Fix the TOML "
                "syntax/values (compare with config.example.toml); existing "
                "configuration files are never overwritten.") from exc
        if options is None:
            try:
                options = self.service_options()
            except LifecycleError as exc:
                raise LifecycleError(
                    f"Invalid configuration {self.config_path}: {exc}. Fix the "
                    "TOML syntax/values (compare with config.example.toml); "
                    "existing configuration files are never overwritten.") from exc
        if settings.invalid_devices:
            details = "; ".join(
                f"{name}: {reason}" for name, reason in settings.invalid_devices)
            raise LifecycleError(
                f"Invalid device configuration in {self.config_path}: {details}. "
                "Fix the referenced [[devices]] entry; see config.example.toml.")
        configured = self._configured_ready_devices(settings)
        if require_ready and not configured:
            raise LifecycleError(
                f"No enabled device with a configured endpoint in {self.config_path}. "
                "Edit an enabled [[devices]] entry (Viewer-only: transport = "
                "'shared_snapshot', address = '127.0.0.1', port = 18082 and an "
                "owner-only token_file), or pass --config with a prepared file.")
        if options.ems_config:
            ems_path = Path(options.ems_config)
            if not ems_path.is_file():
                raise LifecycleError(
                    f"Missing EMS configuration {ems_path}. Run "
                    "./install-sofar-monitor.sh or ./update-sofar-monitor.sh --install "
                    "to initialize config.ems.toml, copy config.ems.example.toml, "
                    "or remove [service].ems_config; existing files are never overwritten.")
            try:
                from ari_sofar.ems.config import (load_ems_config,
                                                  validate_ems_database_separation,
                                                  validate_ems_devices)
                ems_config = load_ems_config(ems_path)
                validate_ems_database_separation(ems_config, settings.database)
                if ems_config.enabled:
                    validate_ems_devices(ems_config,
                                         [device.id for device in settings.devices])
            except (OSError, ValueError) as exc:
                raise LifecycleError(
                    f"Invalid EMS configuration {ems_path}: {exc}. Fix the TOML "
                    "or copy config.ems.example.toml; existing files are never "
                    "overwritten.") from exc
        try:
            from ari_sofar.web.ems_controller import (
                load_ems_controller_view_config_set)
            view_configs = load_ems_controller_view_config_set(self.config_path)
            view_config = view_configs.default
        except (OSError, ValueError) as exc:
            raise LifecycleError(
                f"Invalid [ems_controller] configuration in {self.config_path}: "
                f"{exc}") from exc
        if require_ready:
            from ari_sofar.gateway.security import (TokenFileError,
                                                    load_owner_only_token)
            controller_configs = [("ems_controller", view_config)]
            controller_configs.extend(
                (f"ems_controller.devices.{device_id}", config)
                for device_id, config in sorted(
                    view_configs.devices.items()))
            for scope, controller_config in controller_configs:
                if not controller_config.enabled:
                    continue
                for label, token_file in (
                        ("status_token_file",
                         controller_config.status_token_file),
                        ("config_token_file",
                         controller_config.config_token_file)):
                    if not token_file:
                        continue
                    try:
                        load_owner_only_token(token_file)
                    except TokenFileError as exc:
                        raise LifecycleError(
                            f"Invalid [{scope}].{label}: {exc}. Provision "
                            "an owner-only token file with .venv/bin/python -m "
                            "ari_sofar.lifecycle provision-token --output "
                            f"{token_file}, or copy the controller token over an "
                            "authenticated SSH channel without printing it.") from exc
            for device, interface in configured:
                if interface.transport in ("remote_rtu", "shared_snapshot"):
                    try:
                        load_owner_only_token(interface.token_file)
                    except TokenFileError as exc:
                        raise LifecycleError(
                            f"Credential for device {device.id} interface "
                            f"{interface.id} ({interface.transport}) is invalid: "
                            f"{exc}. Provision a mode-0600 token file at "
                            f"{interface.token_file} (for Viewer-only use: "
                            "ssh REMOTE 'cat TOKEN' | .venv/bin/python -m "
                            "ari_sofar.lifecycle provision-token --stdin --output "
                            f"{interface.token_file}); never print or commit tokens.") from exc
                if interface.use_tls and interface.ca_file and \
                        not Path(interface.ca_file).is_file():
                    raise LifecycleError(
                        f"TLS CA file for device {device.id} interface "
                        f"{interface.id} does not exist: {interface.ca_file}")
            self._check_runtime_ready(settings, manifest=manifest)
        return {
            "configuration": str(self.config_path),
            "devices": [device.id for device, _interface in configured],
            "ems_config": options.ems_config,
            "ems_controller_enabled": bool(view_config.enabled),
            "ems_controller_devices": sorted(view_configs.devices),
            "validated": True,
        }

    def preflight(self, options: ServiceOptions | None = None, *,
                  manifest: dict | None = None) -> dict:
        """Validate dependencies/configuration and fail with actionable text."""
        return self.validate_configuration(
            options, require_ready=True, manifest=manifest)

    def _unit_exec_options(self) -> dict:
        path = self.unit_path if hasattr(self, "unit_path") else self._unit_path()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return {}
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("ExecStart="):
                continue
            try:
                tokens = shlex.split(stripped.split("=", 1)[1])
            except ValueError:
                return {}
            # A user unit for another checkout must not leak options into this
            # repository's lifecycle configuration.
            if str(self.root) not in stripped:
                return {}
            found = {}
            index = 0
            while index < len(tokens):
                token = tokens[index]
                if token in ("--host", "--port", "--ems-config", "--config") and index + 1 < len(tokens):
                    found[token[2:].replace("-", "_")] = tokens[index + 1]
                    index += 2
                    continue
                if token.startswith("--host="):
                    found["host"] = token.split("=", 1)[1]
                elif token.startswith("--port="):
                    found["port"] = token.split("=", 1)[1]
                elif token.startswith("--ems-config="):
                    found["ems_config"] = token.split("=", 1)[1]
                index += 1
            return found
        return {}

    def service_options(self) -> ServiceOptions:
        try:
            from ari_sofar.devices import validate_service_table
            data = self._raw_config()
            service = validate_service_table(data.get("service", {}))
        except LifecycleError:
            raise
        except ValueError as exc:
            raise LifecycleError(str(exc)) from exc
        if service is None:
            service = {}
        # Preserve effective arguments captured when a legacy unit was migrated.
        saved = _read_json(self.state_dir / "service.json", {})
        if not isinstance(saved, dict):
            saved = {}
        legacy = self._unit_exec_options()
        merged = {}
        for source in (saved, legacy):
            for key in ("host", "port", "ems_config"):
                if source.get(key) not in (None, ""):
                    merged[key] = source[key]
        for key in ("host", "port", "ems_config"):
            if key in service:
                merged[key] = service[key]
        host = str(merged.get("host") or "127.0.0.1")
        try:
            port_value = merged.get("port", 8788)
            if isinstance(port_value, bool):
                raise ValueError("boolean port")
            port = int(port_value if port_value is not None else 8788)
        except (TypeError, ValueError) as exc:
            raise LifecycleError("service.port must be an integer") from exc
        if not 1 <= port <= 65535:
            raise LifecycleError("service.port must be 1..65535")
        ems_raw = merged.get("ems_config")
        ems_config = None
        if ems_raw:
            ems_path = Path(os.path.expandvars(str(ems_raw))).expanduser()
            if not ems_path.is_absolute():
                ems_path = self.config_path.parent / ems_path
            ems_config = str(ems_path.resolve())
        auto_explicit = "auto_start" in service
        auto_start = service.get("auto_start") if auto_explicit else None
        if auto_explicit and not isinstance(auto_start, bool):
            raise LifecycleError("service.auto_start must be true or false")
        branch = service.get("branch")
        if branch is not None and (not isinstance(branch, str) or not branch.strip()):
            raise LifecycleError("service.branch must be a non-empty string")
        tunnel_unit = str(service.get("tunnel_unit") or TUNNEL_UNIT_DEFAULT)
        if not tunnel_unit.endswith(".service") or "/" in tunnel_unit or \
                "\\" in tunnel_unit:
            raise LifecycleError(
                "service.tunnel_unit must be a systemd service unit basename")
        return ServiceOptions(
            host=host, port=port, ems_config=ems_config,
            auto_start=auto_start, auto_start_explicit=auto_explicit,
            branch=branch.strip() if isinstance(branch, str) else None,
            tunnel_unit=tunnel_unit)

    def _config_database_path(self) -> Path:
        data = self._raw_config()
        raw = data.get("database", "ari-sofar.sqlite")
        path = Path(os.path.expandvars(str(raw))).expanduser()
        if not path.is_absolute():
            path = self.config_path.parent / path
        return path.resolve()

    def _control_paths(self, options: ServiceOptions | None = None) -> dict:
        options = options or self.service_options()
        database = self._config_database_path()
        audit_base = database
        if options.ems_config:
            try:
                ems = tomllib.loads(Path(options.ems_config).read_text(encoding="utf-8"))
                ems_db = (ems.get("ems") or {}).get("database")
                if ems_db:
                    candidate = Path(os.path.expandvars(str(ems_db))).expanduser()
                    if not candidate.is_absolute():
                        candidate = Path(options.ems_config).parent / candidate
                    audit_base = candidate.resolve()
            except (OSError, ValueError):
                pass
        captures = database.parent / "control-recovery-snapshots"
        legacy = Path.home() / ".local/state/ari-sofar-monitor/unresolved-session-recovery.json"
        return {
            "audit": audit_base.with_name("ari-sofar-control-audit.sqlite"),
            "captures_dir": captures,
            "legacy_capture": legacy,
        }

    def _load_settings_safe(self):
        try:
            from ari_sofar.devices import load_settings
            return load_settings(self.config_path), None
        except Exception as exc:  # noqa: BLE001 - status remains useful on bad config
            return None, f"{type(exc).__name__}: {exc}"

    # --------------------------------------------------------------- HTTP/proc
    def http_json(self, options: ServiceOptions, path: str, *, timeout=2.0):
        url = f"http://{options.connect_host}:{options.port}{path}"
        headers = {"Accept": "application/json"}
        token = self.env.get("ARI_SOFAR_WEB_TOKEN")
        if token:
            encoded = base64.b64encode(f"monitor:{token}".encode()).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        request = Request(url, headers=headers, method="GET")
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            raise LifecycleError(f"HTTP {exc.code} from {path}") from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise LifecycleError(f"Viewer API unavailable at {path}: {exc}") from exc

    def _wait_ready(self, options: ServiceOptions, expected_deployment_id: str | None,
                    timeout: float | None = None) -> dict:
        deadline = time.monotonic() + (self.start_timeout if timeout is None else timeout)
        last_error = "no response"
        while time.monotonic() < deadline:
            try:
                version_info = self.http_json(options, "/api/v1/version", timeout=1.5)
                if expected_deployment_id is not None:
                    app_info = self.http_json(options, "/api/v1/application", timeout=1.5)
                    if app_info.get("deployment_id") != expected_deployment_id:
                        last_error = ("running deployment does not match the activated "
                                      f"deployment ({app_info.get('deployment_id')} != "
                                      f"{expected_deployment_id})")
                        self.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
                        continue
                return {"version": version_info,
                        "application": (self.http_json(options, "/api/v1/application",
                                                       timeout=1.5)
                                        if expected_deployment_id is not None else None)}
            except LifecycleError as exc:
                last_error = str(exc)
            self.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
        raise LifecycleError(f"Application did not become ready: {last_error}")

    def _proc_start_epoch(self, pid: int) -> float | None:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            tail = stat.rsplit(")", 1)[1].split()
            start_ticks = int(tail[19])
            uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
            return time.time() - (uptime - start_ticks / os.sysconf("SC_CLK_TCK"))
        except (OSError, ValueError, IndexError):
            return None

    def _pid_cmdline(self, pid: int) -> list[str]:
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return []
        return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]

    def _pid_cwd(self, pid: int) -> Path:
        try:
            return Path(os.readlink(f"/proc/{pid}/cwd"))
        except OSError:
            return Path("/")

    def _app_cmdline_match(self, pid: int) -> dict | None:
        tokens = self._pid_cmdline(pid)
        if not tokens:
            return None
        joined = " ".join(tokens)
        basenames = {Path(token).name for token in tokens}
        module = ("ari_sofar.cli" in tokens or
                  any(token.endswith("ari_sofar.cli") for token in tokens) or
                  "ari_sofar.lifecycle" in tokens or
                  any(token.endswith("ari_sofar.lifecycle") for token in tokens) or
                  "ari-sofar" in basenames or
                  "ari-sofar-monitor" in basenames)
        if not module:
            return None
        serve = "serve" in tokens
        lifecycle_run = "ari_sofar.lifecycle" in joined and "run" in tokens
        if not (serve or lifecycle_run):
            return None
        config_value = None
        root_value = None
        for index, token in enumerate(tokens):
            if token == "--config" and index + 1 < len(tokens):
                config_value = tokens[index + 1]
            elif token.startswith("--config="):
                config_value = token.split("=", 1)[1]
            elif token == "--root" and index + 1 < len(tokens):
                root_value = tokens[index + 1]
            elif token.startswith("--root="):
                root_value = token.split("=", 1)[1]
        cwd = self._pid_cwd(pid)
        matched = False
        if config_value:
            candidate = Path(config_value).expanduser()
            if not candidate.is_absolute():
                candidate = cwd / candidate
            if candidate.resolve() == self.config_path:
                matched = True
        if not matched and root_value:
            candidate = Path(root_value).expanduser()
            if not candidate.is_absolute():
                candidate = cwd / candidate
            if candidate.resolve() == self.root:
                matched = True
        if not matched and config_value is None and root_value is None:
            # A standalone `ari-sofar serve` started from the repository root
            # uses the default config.toml location.
            if cwd.resolve() == self.root and \
                    self.config_path == (self.root / "config.toml").resolve():
                matched = True
        if not matched:
            return None
        return {"pid": pid, "command": joined[:300],
                "started_at": self._proc_start_epoch(pid),
                "tokens": tokens}

    def _scan_standalone(self) -> list[dict]:
        found = []
        try:
            entries = list(Path("/proc").iterdir())
        except OSError:
            return found
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == os.getpid():
                continue
            info = self._app_cmdline_match(pid)
            if info is not None:
                found.append(info)
        found.sort(key=lambda item: item["pid"])
        return found

    # ----------------------------------------------------------------- systemd
    def _unit_path(self) -> Path:
        override = self.env.get("ARI_SOFAR_SYSTEMD_DIR")
        if override:
            return Path(override).expanduser().resolve() / SERVICE_NAME
        base = Path(self.env.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
        return base / "systemd" / "user" / SERVICE_NAME

    def systemd_available(self) -> bool:
        if str(self.env.get("ARI_SOFAR_DISABLE_SYSTEMD", "")).lower() in ("1", "true", "yes"):
            return False
        if not self.systemctl_bin:
            return False
        result = self._systemctl("show-environment", timeout=4)
        return result.returncode == 0

    def _systemctl(self, *args, timeout=20.0):
        if not self.systemctl_bin:
            class Missing:
                returncode = 127
                stdout = ""
                stderr = "systemctl unavailable"
            return Missing()
        return _run_command([self.systemctl_bin, "--user", *args],
                            env=self.env, timeout=timeout)

    def _systemd_properties(self, unit: str = SERVICE_NAME) -> dict:
        if not self.systemd_available():
            return {}
        result = self._systemctl("show", unit, "--property=ActiveState,SubState,MainPID",
                                 "--no-pager", timeout=5)
        props = {}
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    props[key] = value.strip()
        return props

    def _unit_enabled(self, options: ServiceOptions) -> bool:
        if self.systemd_available():
            result = self._systemctl("is-enabled", SERVICE_NAME, timeout=5)
            return result.returncode == 0 and result.stdout.strip() in (
                "enabled", "enabled-runtime", "static", "indirect")
        return False

    def _unit_enabled_name(self, unit_name: str) -> bool:
        if self.systemd_available():
            result = self._systemctl("is-enabled", unit_name, timeout=5)
            return result.returncode == 0 and result.stdout.strip() in (
                "enabled", "enabled-runtime", "static", "indirect")
        # Offline fallback: inspect the user unit's default.target.wants link.
        unit_dir = self._unit_path().parent
        wants = unit_dir / "default.target.wants" / unit_name
        return wants.exists() or wants.is_symlink()

    def _linger_status(self) -> dict:
        try:
            import pwd
            user = self.env.get("USER") or self.env.get("LOGNAME") or \
                pwd.getpwuid(os.getuid()).pw_name
        except Exception:  # noqa: BLE001
            user = self.env.get("USER") or str(os.getuid())
        override = self.env.get("ARI_SOFAR_LINGER")
        if override is not None:
            normalized = str(override).strip().lower()
            if normalized in ("1", "true", "yes", "enabled"):
                return {"checked": True, "enabled": True, "user": user,
                        "source": "environment_override"}
            if normalized in ("0", "false", "no", "disabled"):
                return {"checked": True, "enabled": False, "user": user,
                        "source": "environment_override"}
        loginctl = self.env.get("ARI_SOFAR_LOGINCTL") or shutil.which("loginctl")
        if not loginctl:
            return {"checked": False, "enabled": None, "user": user,
                    "source": "loginctl_unavailable"}
        result = _run_command(
            [str(loginctl), "show-user", user, "-p", "Linger", "--value"],
            env=self.env, timeout=4)
        if result.returncode != 0:
            return {"checked": False, "enabled": None, "user": user,
                    "source": "loginctl",
                    "error": (result.stderr.strip() or result.stdout.strip()
                              or f"exit {result.returncode}")}
        value = result.stdout.strip().splitlines()[-1].strip().lower() \
            if result.stdout.strip() else ""
        return {"checked": True, "enabled": value in ("yes", "true", "1"),
                "user": user, "source": "loginctl"}

    @staticmethod
    def _unit_ssh_options(exec_start: str) -> dict[str, str]:
        try:
            tokens = shlex.split(exec_start)
        except ValueError:
            return {}
        options: dict[str, str] = {}
        for index, token in enumerate(tokens):
            key = value = None
            if token == "-o" and index + 1 < len(tokens):
                key, _, value = tokens[index + 1].partition("=")
            elif token.startswith("-o") and "=" in token[2:]:
                key, _, value = token[2:].partition("=")
            if key is not None and key not in options:
                # OpenSSH uses the first obtained value for duplicate -o keys;
                # mirror that so a later secure-looking duplicate cannot mask
                # an earlier insecure effective option.
                options[key] = value
        return options

    def _tunnel_unit_audit(self) -> list[dict]:
        unit_dir = self._unit_path().parent
        entries: list[dict] = []
        if not unit_dir.is_dir():
            return entries
        try:
            names = sorted(
                path.name for path in unit_dir.iterdir()
                if path.is_file() and path.name.startswith("ari-sofar-")
                and path.name.endswith(".service")
                and "tunnel" in path.name)
        except OSError:
            return entries
        for name in names:
            path = unit_dir / name
            text = ""
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                entries.append({"unit": name, "path": str(path),
                                "hardened": False,
                                "drift_reasons": [f"unreadable: {exc}"]})
                continue
            reasons: list[str] = []
            exec_start = ""
            lines = text.splitlines()
            for line in lines:
                if line.strip().startswith("ExecStart="):
                    exec_start = line.split("=", 1)[1].strip()
                    break
            if not exec_start:
                reasons.append("missing ExecStart")
            options = self._unit_ssh_options(exec_start)
            for key, expected in TUNNEL_REQUIRED_SSH_OPTIONS.items():
                if options.get(key) != expected:
                    reasons.append(
                        f"SSH option {key}={options.get(key)!r} != {expected!r}")
            if not options.get("UserKnownHostsFile"):
                reasons.append("missing dedicated UserKnownHostsFile")
            try:
                tokens = shlex.split(exec_start) if exec_start else []
            except ValueError:
                tokens = []
                reasons.append("malformed ExecStart quoting")
            if "-i" not in tokens or tokens.index("-i") + 1 >= len(tokens):
                reasons.append("missing dedicated -i identity")
            else:
                identity_token = tokens[tokens.index("-i") + 1]
                if "ari_viewer" not in Path(identity_token).name:
                    reasons.append(
                        "identity is not the dedicated ari_viewer key")
            if any(line.strip() == "ProtectHome=yes" for line in lines):
                reasons.append("ProtectHome=yes blocks home config/keys")
            if not any(line.strip() == "UMask=0077" for line in lines):
                reasons.append("missing UMask=0077")
            if not any(line.strip() == "NoNewPrivileges=yes" for line in lines):
                reasons.append("missing NoNewPrivileges=yes")
            if "Restart=always" not in text:
                reasons.append("missing Restart=always")
            if "StartLimitIntervalSec=0" not in text:
                reasons.append("missing StartLimitIntervalSec=0")
            entries.append({
                "unit": name,
                "path": str(path),
                "managed": MANAGED_MARKER in text,
                "hardened": not reasons,
                "drift_reasons": reasons,
                "enabled": self._unit_enabled_name(name),
                "active": self._systemd_properties(name).get("ActiveState") == "active",
            })
        return entries

    def _automatic_startup_audit(self, options: ServiceOptions,
                                 enabled: bool) -> dict:
        linger = self._linger_status()
        desired_auto = (bool(options.auto_start)
                        if options.auto_start_explicit else bool(enabled))
        linger_required = bool(desired_auto)
        linger_ok = (not linger_required) or bool(linger.get("enabled"))
        tunnel_deps = self._configured_tunnel_dependencies(options)
        expected_enabled = set()
        if desired_auto:
            expected_enabled.add(SERVICE_NAME)
        expected_enabled.update(tunnel_deps)
        unit_dir = self._unit_path().parent
        known_unit_names = {
            SERVICE_NAME, "ari-sofar-gateway.service",
            "ari-sofar-local-acquisition.service",
            "ari-sofar-ems-controller.service", SNAPSHOT_TUNNEL_UNIT,
            CONTROLLER_TUNNEL_UNIT, options.tunnel_unit,
        }
        enabled_units = []
        if self.systemd_available() and unit_dir.is_dir():
            try:
                for path in sorted(unit_dir.glob("ari-sofar-*.service")):
                    if path.is_file() and self._unit_enabled_name(path.name):
                        enabled_units.append(path.name)
            except OSError:
                pass
        unmanaged = sorted(
            name for name in enabled_units
            if name not in known_unit_names and name not in tunnel_deps)
        contradictions: list[str] = []
        if options.auto_start_explicit and options.auto_start and not enabled:
            contradictions.append(
                "service.auto_start=true but the viewer user unit is disabled")
        if options.auto_start_explicit and not options.auto_start and enabled:
            contradictions.append(
                "service.auto_start=false but the viewer user unit is enabled")
        if linger_required and linger.get("checked") and not linger.get("enabled"):
            contradictions.append(
                "automatic startup requires systemd user linger for "
                f"{linger.get('user')}")
        if linger_required and not linger.get("checked"):
            contradictions.append(
                "systemd user linger could not be verified")
        for tunnel in tunnel_deps:
            if self.systemd_available() and not self._unit_enabled_name(tunnel):
                contradictions.append(
                    f"configured tunnel unit {tunnel} is not enabled")
        if unmanaged:
            contradictions.append(
                "enabled unmanaged/extra ari-sofar unit(s): " +
                ", ".join(unmanaged))
        tunnel_audit = self._tunnel_unit_audit()
        drift_units = [item["unit"] for item in tunnel_audit
                       if not item.get("hardened")]
        return {
            "linger": linger,
            "linger_required": linger_required,
            "linger_ok": linger_ok,
            "desired_auto_start": desired_auto,
            "expected_units": sorted(expected_enabled),
            "enabled_ari_sofar_units": sorted(enabled_units),
            "unmanaged_enabled_units": unmanaged,
            "tunnel_unit_drift": drift_units,
            "tunnel_units": tunnel_audit,
            "contradictions": contradictions,
        }

    def _configured_tunnel_dependencies(self, options: ServiceOptions) -> list[str]:
        unit_dir = self._unit_path().parent
        candidates: list[str] = []

        def add(name: str | None, *, require_exists: bool = True) -> None:
            if not name or name == SERVICE_NAME or name in candidates:
                return
            if require_exists and not (unit_dir / name).exists():
                return
            candidates.append(name)

        add(options.tunnel_unit)
        shared_snapshot = False
        settings, _error = self._load_settings_safe()
        if settings is not None:
            try:
                from ari_sofar.devices import (active_communication_interface,
                                               device_has_active_interface)
                for device in settings.devices:
                    if not device.enabled or not device_has_active_interface(device):
                        continue
                    interface = active_communication_interface(device)
                    if interface is not None and interface.transport == "shared_snapshot":
                        shared_snapshot = True
                        break
            except Exception:  # noqa: BLE001
                shared_snapshot = False
        if shared_snapshot:
            add(SNAPSHOT_TUNNEL_UNIT, require_exists=False)
        controller_enabled = False
        try:
            from ari_sofar.web.ems_controller import load_ems_controller_view_config
            view_config = load_ems_controller_view_config(self.config_path)
            controller_enabled = bool(view_config.enabled)
        except Exception:  # noqa: BLE001
            controller_enabled = False
        if controller_enabled:
            add(CONTROLLER_TUNNEL_UNIT, require_exists=False)
        return candidates

    def _render_unit(self, options: ServiceOptions) -> str:
        launcher = self._ensure_launcher()
        tunnel_lines = []
        for unit in self._configured_tunnel_dependencies(options):
            tunnel_lines.append(f"After={unit}")
        for unit in self._configured_tunnel_dependencies(options):
            tunnel_lines.append(f"Wants={unit}")
        exec_parts = [
            str(self.python_bin), str(launcher["path"]),
            "--root", str(self.root), "--config", str(self.config_path),
            "--host", options.host, "--port", str(options.port),
        ]
        if options.ems_config:
            exec_parts.extend(["--ems-config", options.ems_config])
        exec_line = " ".join(shlex.quote(part) for part in exec_parts)
        lines = [
            MANAGED_MARKER,
            "[Unit]",
            "Description=ARI SOFAR Monitor workstation viewer and acquisition service",
            *tunnel_lines,
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "Type=simple",
            f"WorkingDirectory={self.state_dir}",
            "UMask=0077",
            "NoNewPrivileges=yes",
            "Environment=MALLOC_ARENA_MAX=2",
            f"ExecStart={exec_line}",
            "Restart=on-failure",
            "RestartSec=5",
            f"TimeoutStopSec={self.systemd_stop_timeout:g}",
            "KillSignal=SIGTERM",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
        return "\n".join(lines)

    def ensure_systemd_unit(self, options: ServiceOptions) -> bool:
        if not self.systemd_available():
            return False
        unit_path = self._unit_path()
        desired = self._render_unit(options)
        existing = unit_path.read_text(encoding="utf-8") if unit_path.is_file() else None
        changed = existing != desired
        new_unit = existing is None
        if changed:
            if existing is not None:
                backup_dir = self.state_dir / "backups"
                backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                backup = backup_dir / f"{SERVICE_NAME}.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.bak"
                _atomic_text(backup, existing, 0o600)
                if MANAGED_MARKER not in existing:
                    legacy = self._unit_exec_options()
                    saved = _read_json(self.state_dir / "service.json", {})
                    if not isinstance(saved, dict):
                        saved = {}
                    preserved = {key: options.host if key == "host" else
                                 options.port if key == "port" else
                                 options.ems_config
                                 for key in ("host", "port", "ems_config")}
                    legacy_merged = dict(saved)
                    for key, value in preserved.items():
                        if value not in (None, ""):
                            legacy_merged.setdefault(key, value)
                    # Keep explicit config keys authoritative on future reads;
                    # service.json only carries legacy/effective options.
                    _safe_json(self.state_dir / "service.json", legacy_merged)
            _atomic_text(unit_path, desired, 0o644)
            result = self._systemctl("daemon-reload", timeout=10)
            if result.returncode != 0:
                raise LifecycleError(
                    "systemctl daemon-reload failed: " +
                    (result.stderr.strip() or result.stdout.strip()))
        if options.auto_start_explicit:
            action = "enable" if options.auto_start else "disable"
            result = self._systemctl(action, SERVICE_NAME, timeout=10)
            if result.returncode != 0:
                raise LifecycleError(
                    f"systemctl {action} {SERVICE_NAME} failed: " +
                    (result.stderr.strip() or result.stdout.strip()))
        elif new_unit:
            # Manual viewer startup is the default for new installations.
            result = self._systemctl("disable", SERVICE_NAME, timeout=10)
            if result.returncode != 0:
                raise LifecycleError(
                    f"systemctl disable {SERVICE_NAME} failed: " +
                    (result.stderr.strip() or result.stdout.strip()))
        return True

    # ------------------------------------------------------------- deployments
    def _runtime_files(self, base: Path) -> list[Path]:
        files = []
        for relative in RUNTIME_PATHS:
            candidate = base / relative
            if candidate.is_file():
                files.append(candidate)
            elif candidate.is_dir():
                for path in sorted(candidate.rglob("*")):
                    if not path.is_file():
                        continue
                    parts = set(path.parts)
                    if "__pycache__" in parts or path.suffix in (".pyc", ".pyo"):
                        continue
                    files.append(path)
        return files

    def _fingerprint(self, base: Path) -> str:
        digest = hashlib.sha256()
        for path in self._runtime_files(base):
            relative = path.relative_to(base).as_posix()
            digest.update(relative.encode("utf-8") + b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    def _manifest(self, deployment_dir: Path, *, revision: str | None,
                  branch: str | None, dirty: bool, fingerprint: str,
                  source_root: Path, deployment_id: str | None = None) -> dict:
        version = _version_from_pyproject(deployment_dir / "pyproject.toml")
        schema = _schema_from_storage(
            deployment_dir / "src/ari_sofar/storage.py")
        launcher = self._ensure_launcher()
        try:
            dependency_digest, _requirements = _dependency_spec(
                deployment_dir / "pyproject.toml")
        except LifecycleError:
            dependency_digest = None
        binding_fingerprint = hashlib.sha256(
            (fingerprint + ":" + launcher["sha256"]).encode("utf-8")
        ).hexdigest()
        dep_id = deployment_id or (
            f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-"
            f"{(revision or 'local')[:12]}-{fingerprint[:12]}-{uuid.uuid4().hex[:6]}")
        return {
            "contract": DEPLOYMENT_CONTRACT,
            "deployment_id": dep_id,
            "version": version,
            "revision": revision,
            "branch": branch,
            "dirty": bool(dirty),
            "source_fingerprint": fingerprint,
            "binding_fingerprint": binding_fingerprint,
            "schema_version": schema,
            "created_at": _utc_now(),
            "source_root": str(source_root),
            "deployment_dir": str(deployment_dir),
            "runtime_paths": list(RUNTIME_PATHS),
            "launcher_contract": launcher["contract"],
            "launcher_path": launcher["path"],
            "launcher_sha256": launcher["sha256"],
            "environment": {
                "python": str(self.python_bin),
                "venv": str(self.python_bin.parent.parent),
                "spec_hash": dependency_digest,
                "marker": str(self._dependencies_marker()),
                "transactional": False,
            },
        }

    def _git(self, *args, timeout=30.0):
        return _run_command(["git", "-C", str(self.root), *args],
                            env=self._base_env(), timeout=timeout)

    def _git_revision_info_state(self) -> tuple[str | None, str | None, bool, bool]:
        revision_result = self._git("rev-parse", "--verify", "HEAD")
        if revision_result.returncode != 0 or not revision_result.stdout.strip():
            return None, None, True, False
        revision = revision_result.stdout.strip()
        branch_result = self._git("symbolic-ref", "--quiet", "--short", "HEAD")
        branch = (branch_result.stdout.strip()
                  if branch_result.returncode == 0 else None)
        status_result = self._git("status", "--porcelain", "--",
                                  *RUNTIME_PATHS)
        if status_result.returncode != 0:
            return revision, branch, True, False
        return revision, branch, bool(status_result.stdout.strip()), True

    def _copy_working_tree(self, target: Path) -> None:
        for relative in RUNTIME_PATHS:
            source = self.root / relative
            destination = target / relative
            if source.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
            elif source.is_dir():
                for path in sorted(source.rglob("*")):
                    if not path.is_file():
                        continue
                    if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
                        continue
                    rel = path.relative_to(self.root)
                    dest = target / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, dest)

    def _new_deployment_dir(self) -> Path:
        self.deployments_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.deployments_dir / f".staging-{uuid.uuid4().hex}"
        path.mkdir(mode=0o700)
        return path

    def _finalize_staging(self, staging: Path, manifest_base: dict) -> dict:
        fingerprint = self._fingerprint(staging)
        manifest = self._manifest(
            staging, revision=manifest_base.get("revision"),
            branch=manifest_base.get("branch"),
            dirty=bool(manifest_base.get("dirty")),
            fingerprint=fingerprint, source_root=self.root,
            deployment_id=manifest_base.get("deployment_id"))
        # Replace staging path with its final immutable directory name.
        final = self.deployments_dir / manifest["deployment_id"]
        if final.exists():
            shutil.rmtree(staging)
        else:
            staging.rename(final)
        manifest["deployment_dir"] = str(final)
        _safe_json(final / "release.json", manifest)
        return manifest

    def ensure_deployment_from_working_tree(self) -> dict:
        active = self._load_active()
        current = active.get("current")
        active_usable = False
        if current:
            try:
                self._validate_active_deployment(current)
                active_usable = True
            except LifecycleError:
                active_usable = False
        revision, branch, dirty, git_ok = self._git_revision_info_state()
        if active_usable:
            rollback_pin = active.get("rollback_pin")
            if (isinstance(rollback_pin, dict) and
                    rollback_pin.get("deployment_id") ==
                    current.get("deployment_id")):
                # Explicit operator rollback remains pinned across starts and
                # restarts until a new update/deployment replaces it.
                return current
            if not git_ok:
                # Corrupt/unavailable Git metadata must not prevent restart of
                # a verified active snapshot (DEP-02).
                return current
            try:
                fingerprint = self._fingerprint(self.root)
            except (OSError, ValueError):
                return current
            if (current.get("source_fingerprint") == fingerprint and
                    current.get("revision") == revision and
                    bool(current.get("dirty")) == dirty):
                return current
            if dirty:
                # Dirty working tree changes never replace the verified active
                # deployment on restart/start.
                return current
        fingerprint = self._fingerprint(self.root)
        staging = self._new_deployment_dir()
        final: Path | None = None
        try:
            self._copy_working_tree(staging)
            manifest = self._finalize_staging(
                staging, {"revision": revision, "branch": branch, "dirty": dirty})
            final = Path(manifest["deployment_dir"])
            # Verify database schema compatibility BEFORE changing the active
            # deployment pointer (DEP-06 fail-closed).
            current_db_schema = self._current_database_schema()
            target_schema = manifest.get("schema_version")
            if (isinstance(target_schema, int) and current_db_schema is not None and
                    current_db_schema > target_schema):
                raise LifecycleError(
                    f"Prepared deployment supports database schema v{target_schema}, "
                    f"but the configured database is v{current_db_schema}; "
                    "downgrade refused")
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            if final is not None and final.exists():
                shutil.rmtree(final, ignore_errors=True)
            raise
        self._activate_deployment(manifest)
        return manifest

    # ------------------------------------------------------- snapshot pruning
    def _deployment_retain_count(self) -> int:
        raw = self.env.get("ARI_SOFAR_DEPLOYMENT_RETENTION", "2")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = 2
        return max(2, value)

    @staticmethod
    def _path_size(path: Path) -> int:
        if path.is_file():
            try:
                return path.stat().st_size
            except OSError:
                return 0
        total = 0
        try:
            entries = list(path.rglob("*"))
        except OSError:
            return 0
        for entry in entries:
            if entry.is_file() and not entry.is_symlink():
                try:
                    total += entry.stat().st_size
                except OSError:
                    pass
        return total

    def _deployments_summary(self) -> dict:
        directory = self.deployments_dir
        snapshot_count = 0
        total_bytes = 0
        if directory.is_dir():
            for entry in directory.iterdir():
                if entry.name.startswith("."):
                    continue
                if entry.is_dir() and (entry / "release.json").is_file():
                    snapshot_count += 1
                    total_bytes += self._path_size(entry)
        active = self._load_active()
        return {
            "directory": str(directory),
            "snapshot_count": snapshot_count,
            "total_bytes": total_bytes,
            "retain_count": self._deployment_retain_count(),
            "active_deployment_id": (active.get("current") or {}).get("deployment_id"),
            "previous_deployment_id": (active.get("previous") or {}).get("deployment_id"),
        }

    def _remove_unreferenced_deployment(self, manifest: dict | None) -> bool:
        """Remove an unactivated prepared snapshot after a failed update."""
        if not isinstance(manifest, dict):
            return False
        deployment_id = manifest.get("deployment_id")
        raw_dir = manifest.get("deployment_dir")
        if not deployment_id or not raw_dir:
            return False
        active = self._load_active()
        keep = {(active.get("current") or {}).get("deployment_id"),
                (active.get("previous") or {}).get("deployment_id")}
        if deployment_id in keep:
            return False
        directory = Path(raw_dir).resolve()
        try:
            directory.relative_to(self.deployments_dir.resolve())
        except ValueError:
            return False
        if not directory.is_dir():
            return False
        try:
            shutil.rmtree(directory)
            return True
        except OSError:
            return False

    def _prune_deployments(self) -> dict:
        directory = self.deployments_dir
        result = {
            "contract": PRUNE_CONTRACT,
            "retain_count": self._deployment_retain_count(),
            "kept": [],
            "removed": [],
            "removed_count": 0,
            "removed_bytes": 0,
            "cleanup_removed": [],
            "bytes_freed": 0,
            "errors": [],
        }
        if not directory.is_dir():
            return result
        active = self._load_active()
        keep_ids: set[str] = set()
        for item in (active.get("current"), active.get("previous")):
            if isinstance(item, dict) and item.get("deployment_id"):
                keep_ids.add(str(item["deployment_id"]))
        verified: list[tuple[str, float, Path]] = []
        for entry in sorted(directory.iterdir(), key=lambda item: item.name):
            if entry.name.startswith(".staging-") and entry.is_dir():
                size = self._path_size(entry)
                try:
                    shutil.rmtree(entry)
                    result["cleanup_removed"].append(entry.name)
                    result["bytes_freed"] += size
                except OSError as exc:
                    result["errors"].append(
                        {"path": str(entry), "error": str(exc)})
                continue
            if entry.name.startswith(".archive-"):
                if entry.is_file():
                    size = self._path_size(entry)
                    try:
                        entry.unlink()
                        result["cleanup_removed"].append(entry.name)
                        result["bytes_freed"] += size
                    except OSError as exc:
                        result["errors"].append(
                            {"path": str(entry), "error": str(exc)})
                continue
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            release = _read_json(entry / "release.json", {})
            if not isinstance(release, dict) or \
                    release.get("contract") != DEPLOYMENT_CONTRACT:
                continue
            if release.get("deployment_id") != entry.name:
                continue
            try:
                created_ts = datetime.fromisoformat(
                    str(release.get("created_at") or "")).timestamp()
            except (ValueError, TypeError):
                try:
                    created_ts = entry.stat().st_mtime
                except OSError:
                    created_ts = 0.0
            verified.append((entry.name, created_ts, entry))
        keep = set(keep_ids)
        for name, _ts, entry in sorted(verified, key=lambda item: item[1],
                                       reverse=True):
            if len(keep) >= result["retain_count"]:
                break
            if entry.exists():
                keep.add(name)
        # Always retain active/previous even when the policy count is smaller.
        result["kept"] = sorted(keep)
        for name, _ts, entry in verified:
            if name in keep:
                continue
            size = self._path_size(entry)
            try:
                shutil.rmtree(entry)
                result["removed"].append(name)
                result["removed_count"] += 1
                result["removed_bytes"] += size
                result["bytes_freed"] += size
            except OSError as exc:
                result["errors"].append({"path": str(entry), "error": str(exc)})
        return result

    def prepare_deployment_from_commit(self, revision: str, branch: str) -> dict:
        active = self._load_active()
        current = active.get("current")
        if current and current.get("revision") == revision and not current.get("dirty"):
            dep_dir = self._deployment_dir(current)
            if dep_dir and (dep_dir / "release.json").is_file():
                manifest = _read_json(dep_dir / "release.json")
                if isinstance(manifest, dict) and manifest.get("contract") == DEPLOYMENT_CONTRACT:
                    return manifest
        staging = self._new_deployment_dir()
        archive = staging.parent / f".archive-{uuid.uuid4().hex}.tar"
        try:
            archive_paths = ["pyproject.toml", "src/ari_sofar", "registers"]
            lock_check = self._git("cat-file", "-e", f"{revision}:requirements.lock")
            if lock_check.returncode == 0:
                archive_paths.append("requirements.lock")
            result = _run_command(
                ["git", "-C", str(self.root), "archive", "--format=tar",
                 "--output", str(archive), revision, *archive_paths],
                env=self._base_env(), timeout=60)
            if result.returncode != 0:
                raise LifecycleError(
                    f"git archive failed for {revision}: {result.stderr.strip()}")
            with tarfile.open(archive, "r:") as tar:
                for member in tar.getmembers():
                    name = member.name
                    if name.startswith("/") or ".." in Path(name).parts:
                        raise LifecycleError("Unsafe path in prepared deployment archive")
                    if not member.isfile():
                        continue
                    destination = staging / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    source = tar.extractfile(member)
                    if source is None:
                        continue
                    with source, destination.open("wb") as handle:
                        shutil.copyfileobj(source, handle)
            manifest = self._finalize_staging(
                staging, {"revision": revision, "branch": branch, "dirty": False})
            return manifest
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise
        finally:
            if archive.exists():
                archive.unlink()

    def validate_deployment(self, manifest: dict) -> None:
        directory = Path(manifest["deployment_dir"])
        if manifest.get("contract") != DEPLOYMENT_CONTRACT:
            raise LifecycleError("Prepared deployment manifest contract is invalid")
        if not (directory / "pyproject.toml").is_file():
            raise LifecycleError("Prepared deployment is missing pyproject.toml")
        if not (directory / "src/ari_sofar/__init__.py").is_file():
            raise LifecycleError("Prepared deployment is missing the ari_sofar package")
        frontend = directory / "src/ari_sofar/web/frontend/index.html"
        if not frontend.is_file():
            raise LifecycleError("Prepared deployment is missing frontend assets")
        release = _read_json(directory / "release.json", {})
        if not isinstance(release, dict) or release.get("contract") != DEPLOYMENT_CONTRACT:
            raise LifecycleError("Prepared deployment release.json is missing/invalid")
        launcher = self._ensure_launcher()
        if manifest.get("launcher_sha256") != launcher["sha256"] or \
                manifest.get("launcher_contract") != LAUNCHER_CONTRACT:
            raise LifecycleError(
                "Prepared deployment launcher binding is missing or does not "
                "match the stable state-owned launcher")
        expected_fp = manifest.get("source_fingerprint")
        if isinstance(expected_fp, str) and self._fingerprint(directory) != expected_fp:
            raise LifecycleError(
                "Prepared deployment snapshot fingerprint does not match its manifest")
        interpreter = self.python_bin if self.python_bin.is_file() else Path(sys.executable)
        result = _run_command(
            [str(interpreter), "-m", "compileall", "-q", str(directory / "src")],
            env=self._base_env(), timeout=60)
        if result.returncode != 0:
            raise LifecycleError(
                "Prepared deployment failed Python validation: "
                + (result.stderr.strip() or result.stdout.strip()))

    def _current_database_schema(self) -> int | None:
        try:
            database = self._config_database_path()
        except LifecycleError:
            raise
        if not database.exists():
            # A genuinely absent database is a fresh installation and is
            # allowed. Any existing path must be inspectable (DEP-06).
            return None
        if not database.is_file():
            raise LifecycleError(
                f"Configured database path exists but is not a regular file: "
                f"{database}; refusing deployment/start/rollback")
        try:
            connection = open_sqlite_readonly(
                database, timeout=5, busy_timeout_ms=5000)
            try:
                tables = {
                    row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")
                }
                if "schema_info" not in tables:
                    raise LifecycleError(
                        f"Configured database {database} has an unknown schema "
                        "(missing schema_info); refusing fail-closed")
                row = connection.execute(
                    "SELECT version FROM schema_info LIMIT 1").fetchone()
                if row is None or row[0] is None:
                    raise LifecycleError(
                        f"Configured database {database} has an unknown/empty "
                        "schema version; refusing fail-closed")
                if isinstance(row[0], bool):
                    raise LifecycleError(
                        f"Configured database {database} has an invalid schema "
                        "version; refusing fail-closed")
                version = int(row[0])
                if version <= 0:
                    raise LifecycleError(
                        f"Configured database {database} has an invalid schema "
                        f"version {version}; refusing fail-closed")
                return version
            finally:
                connection.close()
        except LifecycleError:
            raise
        except ReadOnlySqliteUnavailable as exc:
            raise LifecycleError(
                "Configured database cannot be inspected read-only: "
                f"{exc.reason}; refusing fail-closed") from exc
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise LifecycleError(
                f"Configured database {database} schema is unreadable/corrupt/"
                f"locked ({type(exc).__name__}: {exc}); refusing fail-closed"
            ) from exc

    def _check_schema_compatibility(self, deployment: dict, current: int | None, *,
                                    phase: str) -> None:
        target_schema = deployment.get("schema_version")
        if isinstance(target_schema, bool) or not isinstance(target_schema, int):
            return
        if current is None or current <= target_schema:
            return
        if phase == "rollback":
            raise LifecycleError(
                "Previous deployment is preserved but rollback is incompatible "
                "with the current database schema")
        if phase == "restart":
            raise LifecycleError(
                f"Cannot restart deployment supporting schema v{target_schema}: "
                f"configured database is schema v{current}")
        if phase == "post-stop":
            raise LifecycleError(
                "Post-stop database schema validation failed: deployment supports "
                f"schema v{target_schema}, but the configured database is "
                f"v{current}; downgrade refused")
        raise LifecycleError(
            f"Prepared deployment supports database schema v{target_schema}, "
            f"but the configured database is v{current}; downgrade refused")

    def _quiescent_database_schema(self, options: ServiceOptions) -> int | None:
        instance = self._inspect_running(options)
        if instance.get("running"):
            raise LifecycleError(
                "Viewer is still running; refusing database schema validation "
                "while the database may be live")
        held = self.ownership_status()
        if held:
            details = ", ".join(
                f"{item['device_id']} (pid {(item.get('owner') or {}).get('pid', '?')})"
                for item in held)
            raise LifecycleError(
                "Local acquisition ownership remains held while validating the "
                f"database schema: {details}; refusing to treat storage as quiescent")
        return self._current_database_schema()

    def _live_database_schema(self, options: ServiceOptions, instance: dict,
                              active_manifest: dict | None) -> int:
        if not isinstance(instance, dict) or not instance.get("running"):
            raise LifecycleError(
                "Cannot establish authoritative live database metadata because "
                "the Viewer is not verified running")
        if not isinstance(active_manifest, dict):
            raise LifecycleError(
                "Cannot verify running application database metadata without an "
                "active deployment manifest")
        try:
            payload = self.http_json(options, "/api/v1/application", timeout=3.0)
        except LifecycleError as exc:
            raise LifecycleError(
                "Cannot verify running application database metadata: "
                f"{exc}; refusing without stopping the Viewer") from exc
        if not isinstance(payload, dict):
            raise LifecycleError(
                "Running application metadata is invalid; refusing without "
                "stopping the Viewer")
        if payload.get("identity_contract") != RUNTIME_IDENTITY_CONTRACT:
            raise LifecycleError(
                "Running application identity contract is missing or incompatible; "
                "refusing without stopping the Viewer")
        if payload.get("deployment_id") != active_manifest.get("deployment_id"):
            raise LifecycleError(
                "Running application deployment identity does not match the active "
                "deployment manifest; refusing without stopping the Viewer")
        if payload.get("running_revision") != active_manifest.get("revision"):
            raise LifecycleError(
                "Running application revision does not match the active deployment "
                "manifest; refusing without stopping the Viewer")
        expected_fingerprint = active_manifest.get("source_fingerprint")
        if expected_fingerprint and payload.get("source_fingerprint") != expected_fingerprint:
            raise LifecycleError(
                "Running application source fingerprint does not match the active "
                "deployment manifest; refusing without stopping the Viewer")
        expected_version = active_manifest.get("version")
        if expected_version and payload.get("running_version") != expected_version:
            raise LifecycleError(
                "Running application version does not match the active deployment "
                "manifest; refusing without stopping the Viewer")
        if payload.get("revision_source") != "deployment_manifest":
            raise LifecycleError(
                "Running application does not report a managed deployment identity; "
                "refusing without stopping the Viewer")
        has_schema = "database_schema_version" in payload
        has_identity = "database_identity" in payload
        if has_schema or has_identity:
            if not (has_schema and has_identity):
                raise LifecycleError(
                    "Running application database identity/schema metadata is "
                    "incomplete; refusing without stopping the Viewer")
            schema_version = payload.get("database_schema_version")
            if (isinstance(schema_version, bool) or
                    not isinstance(schema_version, int) or
                    schema_version <= 0):
                raise LifecycleError(
                    "Running application database schema metadata is invalid; "
                    "refusing without stopping the Viewer")
            expected_identity = database_identity(self._config_database_path())
            identity = payload.get("database_identity")
            if not isinstance(identity, str) or identity != expected_identity:
                raise LifecycleError(
                    "Running application database identity does not match the "
                    "configured database; refusing without stopping the Viewer")
            return schema_version
        # Migration compatibility for managed Viewers deployed before database
        # identity/schema metadata existed. Their startup initialized/migrated
        # the configured database to the verified active manifest schema.
        manifest_schema = active_manifest.get("schema_version")
        if (isinstance(manifest_schema, bool) or
                not isinstance(manifest_schema, int) or manifest_schema <= 0):
            raise LifecycleError(
                "Running application does not expose database schema metadata and "
                "the active deployment manifest has no valid schema_version; "
                "refusing without stopping the Viewer")
        return manifest_schema

    def _rollback_schema_compatible(self, deployment: dict) -> bool:
        target_schema = deployment.get("schema_version")
        current = self._current_database_schema()
        if current is None or not isinstance(target_schema, int):
            return current is None or isinstance(target_schema, int)
        return current <= target_schema

    # ---------------------------------------------------------- dependencies
    def _dependencies_marker(self) -> Path:
        return self.state_dir / "dependencies.json"

    def _clean_env(self) -> dict:
        env = dict(self.env)
        env.pop("PYTHONPATH", None)
        env.setdefault("PATH", os.environ.get("PATH", ""))
        return env

    def _measure_environment(self, python_bin: Path, pyproject_path: Path) -> dict:
        try:
            doc = _pyproject_document(pyproject_path)
        except LifecycleError:
            doc = {}
        project = doc.get("project") if isinstance(doc.get("project"), dict) else {}
        digest, requirements = _dependency_spec(pyproject_path)
        _lock_path, lock_pins, _lock_digest = _lockfile_info(pyproject_path)
        names = set(_exact_requirement_pins(requirements))
        names.update(lock_pins)
        project_name = project.get("name")
        if project_name:
            names.add(_normalize_dist_name(project_name))
        script = (
            "import importlib.metadata as m, json, platform, sys\n"
            "dists = {}\n"
            "for name in sys.argv[1:]:\n"
            "    try:\n"
            "        dists[name] = m.version(name)\n"
            "    except Exception:\n"
            "        pass\n"
            "freeze = []\n"
            "seen = set()\n"
            "for dist in m.distributions():\n"
            "    try:\n"
            "        name = dist.metadata['Name']\n"
            "        version = dist.version\n"
            "    except Exception:\n"
            "        continue\n"
            "    if name and name.lower() not in seen:\n"
            "        seen.add(name.lower())\n"
            "        freeze.append(f'{name}=={version}')\n"
            "print(json.dumps({'python_version': platform.python_version(),\n"
            "                  'python_implementation': platform.python_implementation(),\n"
            "                  'distributions': dists, 'freeze': sorted(freeze)}))\n"
        )
        result = _run_command(
            [str(python_bin), "-c", script, *sorted(names)],
            env=self._clean_env(), timeout=20)
        if result.returncode != 0:
            detail = (result.stderr.strip() or result.stdout.strip())[-500:]
            raise LifecycleError(
                f"Cannot inspect dependency environment with {python_bin}: "
                + (detail or f"exit {result.returncode}"))
        try:
            parsed = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise LifecycleError(
                f"Cannot parse dependency environment report from {python_bin}") from exc
        if not isinstance(parsed, dict):
            raise LifecycleError("Dependency environment report must be an object")
        return parsed

    def _find_dependency_marker(self, pyproject_path: Path, python_bin: Path,
                                marker_path: Path | None = None):
        candidate = Path(marker_path) if marker_path else self._dependencies_marker()
        if candidate.is_file():
            data = _read_json(candidate, {})
            if isinstance(data, dict):
                return data, candidate
        digest, _requirements = _dependency_spec(pyproject_path)
        legacy_candidates = []
        try:
            legacy_candidates.append(python_bin.parent.parent / ".sofar-pyproject")
        except Exception:
            pass
        legacy_candidates.append(self.root / ".venv" / ".sofar-pyproject")
        seen = set()
        for legacy in legacy_candidates:
            key = str(legacy)
            if key in seen or not legacy.is_file():
                continue
            seen.add(key)
            try:
                legacy_digest, _ = _dependency_spec(legacy)
            except LifecycleError:
                continue
            if legacy_digest == digest:
                return {
                    "contract": DEPENDENCIES_CONTRACT,
                    "spec_hash": digest,
                    "source": "legacy_pyproject_marker",
                }, legacy
        return None, None

    def _build_dependency_marker(self, pyproject_path: Path, python_bin: Path,
                                 digest: str, requirements,
                                 marker_path: Path | None = None) -> dict:
        doc = _pyproject_document(pyproject_path)
        project = doc.get("project") if isinstance(doc.get("project"), dict) else {}
        measured = self._measure_environment(python_bin, pyproject_path)
        lock_path, _lock_pins, lock_digest = _lockfile_info(pyproject_path)
        distributions = {
            _normalize_dist_name(name): str(version)
            for name, version in (measured.get("distributions") or {}).items()
        }
        payload = {
            "contract": DEPENDENCIES_CONTRACT,
            "spec_hash": digest,
            "project_name": project.get("name"),
            "project_version": project.get("version"),
            "requires_python": project.get("requires-python"),
            "python_version": measured.get("python_version"),
            "python_implementation": measured.get("python_implementation"),
            "installed_distributions": distributions,
            "freeze": list(measured.get("freeze") or []),
            "lock_path": str(lock_path) if lock_path else None,
            "lock_sha256": lock_digest,
            "requirements": sorted(str(item) for item in requirements),
            "recorded_at": _utc_now(),
        }
        target = Path(marker_path) if marker_path else self._dependencies_marker()
        _safe_json(target, payload)
        return payload

    def dependencies_current(self, pyproject_path: Path) -> bool:
        digest, requirements = _dependency_spec(pyproject_path)
        marker = _read_json(self._dependencies_marker(), {})
        lock_path, _lock_pins, lock_digest = _lockfile_info(pyproject_path)
        if isinstance(marker, dict) and marker.get("spec_hash") == digest:
            if lock_digest is not None and marker.get("lock_sha256") not in (None, lock_digest):
                return False
            if marker.get("lock_sha256") is None and lock_digest is not None:
                return False
            try:
                doc = _pyproject_document(pyproject_path)
                version = (doc.get("project") or {}).get("version")
            except LifecycleError:
                version = None
            if marker.get("project_version") not in (None, version):
                return False
            return True
        legacy = self.root / ".venv" / ".sofar-pyproject"
        if legacy.is_file():
            try:
                legacy_digest, _ = _dependency_spec(legacy)
                if legacy_digest == digest and self.python_bin.is_file():
                    try:
                        self._build_dependency_marker(
                            pyproject_path, self.python_bin, digest,
                            requirements, self._dependencies_marker())
                    except LifecycleError:
                        _safe_json(self._dependencies_marker(), {
                            "contract": DEPENDENCIES_CONTRACT,
                            "spec_hash": digest,
                            "recorded_at": _utc_now(),
                            "source": "legacy_pyproject_marker",
                        })
                    return True
            except LifecycleError:
                pass
        return False

    def ensure_venv(self) -> None:
        if self.python_bin.is_file():
            return
        self.python_bin.parent.parent.mkdir(parents=True, exist_ok=True)
        result = _run_command([sys.executable, "-m", "venv",
                               str(self.python_bin.parent.parent)],
                              env=self._clean_env(), timeout=180)
        if result.returncode != 0 or not self.python_bin.is_file():
            raise LifecycleError(
                "Cannot create .venv: " + (result.stderr.strip() or result.stdout.strip()))

    def _install_project_into_env(self, python_bin: Path, pyproject_path: Path,
                                  *, constraint: Path | None = None) -> None:
        extras = ",".join(DEFAULT_EXTRAS)
        project_path = pyproject_path.parent
        project_spec = f"{project_path}[{extras}]"
        command = [
            str(python_bin), "-m", "pip", "install",
            "--disable-pip-version-check", "--no-input",
        ]
        if constraint is not None:
            command.extend(["--constraint", str(constraint)])
        command.append(project_spec)
        result = _run_command(
            command, cwd=pyproject_path.parent, env=self._clean_env(), timeout=900)
        if result.returncode != 0:
            raise LifecycleError(
                "Dependency installation failed: "
                + (result.stderr.strip() or result.stdout.strip())[-1000:])

    def install_dependencies(self, pyproject_path: Path) -> bool:
        if self.dependencies_current(pyproject_path):
            return False
        self.ensure_venv()
        digest, requirements = _dependency_spec(pyproject_path)
        lock_path, _lock_pins, _lock_digest = _lockfile_info(pyproject_path)
        self._install_project_into_env(
            self.python_bin, pyproject_path, constraint=lock_path)
        self._build_dependency_marker(
            pyproject_path, self.python_bin, digest, requirements,
            self._dependencies_marker())
        return True

    def _create_staged_venv(self, staging: Path) -> Path:
        ensure_dir = staging.parent
        ensure_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        result = _run_command(
            [sys.executable, "-m", "venv", str(staging)],
            env=self._clean_env(), timeout=180)
        python_bin = staging / "bin" / "python"
        if result.returncode != 0 or not python_bin.is_file():
            raise LifecycleError(
                "Cannot create transactional deployment virtual environment: "
                + (result.stderr.strip() or result.stdout.strip()))
        try:
            os.chmod(staging, 0o700)
        except OSError:
            pass
        return python_bin

    def prepare_deployment_environment(self, manifest: dict) -> dict:
        """Prepare a transactionally isolated per-deployment Python environment.

        A failed preparation removes only its staging directory; the currently
        active/rollback environment is never mutated (DEP-04).
        """
        directory = Path(manifest["deployment_dir"])
        pyproject = directory / "pyproject.toml"
        digest, requirements = _dependency_spec(pyproject)
        active = self._load_active()
        current_env = ((active.get("current") or {}).get("environment")
                       if isinstance(active.get("current"), dict) else None)
        if not isinstance(current_env, dict):
            current_env = {}
        if current_env.get("spec_hash") == digest and current_env.get("python"):
            python = Path(str(current_env["python"]))
            marker_path = Path(str(current_env["marker"])) \
                if current_env.get("marker") else None
            try:
                self._validate_dependency_environment(
                    pyproject, python, marker_path=marker_path,
                    manifest_version=manifest.get("version"))
            except LifecycleError:
                pass
            else:
                return {"updated": False, "environment": dict(current_env)}
        venvs_dir = self.state_dir / "venvs"
        venvs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        final = venvs_dir / digest
        final_python = final / "bin" / "python"
        final_marker = final / "dependencies.json"
        if final_python.is_file() and final_marker.is_file():
            try:
                self._validate_dependency_environment(
                    pyproject, final_python, marker_path=final_marker,
                    manifest_version=manifest.get("version"))
            except LifecycleError:
                pass
            else:
                return {
                    "updated": current_env.get("spec_hash") != digest,
                    "environment": {
                        "python": str(final_python),
                        "venv": str(final),
                        "spec_hash": digest,
                        "marker": str(final_marker),
                        "transactional": True,
                    },
                }
        staging = venvs_dir / f".staging-{uuid.uuid4().hex}"
        try:
            staging_python = self._create_staged_venv(staging)
            lock_path, _lock_pins, lock_digest = _lockfile_info(pyproject)
            if lock_path is not None:
                result = _run_command(
                    [str(staging_python), "-m", "pip", "install",
                     "--disable-pip-version-check", "--no-input",
                     "--requirement", str(lock_path)],
                    cwd=directory, env=self._clean_env(), timeout=900)
                if result.returncode != 0:
                    raise LifecycleError(
                        "Locked dependency installation failed: "
                        + (result.stderr.strip() or result.stdout.strip())[-1000:])
                result = _run_command(
                    [str(staging_python), "-m", "pip", "install",
                     "--disable-pip-version-check", "--no-input",
                     "--no-deps", str(directory)],
                    cwd=directory, env=self._clean_env(), timeout=900)
                if result.returncode != 0:
                    raise LifecycleError(
                        "Project metadata installation failed: "
                        + (result.stderr.strip() or result.stdout.strip())[-1000:])
            else:
                self._install_project_into_env(
                    staging_python, pyproject, constraint=None)
            staging_marker = staging / "dependencies.json"
            marker = self._build_dependency_marker(
                pyproject, staging_python, digest, requirements, staging_marker)
            self._validate_dependency_environment(
                pyproject, staging_python, marker_path=staging_marker,
                manifest_version=manifest.get("version"))
            old_final = None
            if final.exists():
                old_final = venvs_dir / f".old-{digest[:12]}-{uuid.uuid4().hex}"
                final.rename(old_final)
            try:
                staging.rename(final)
            except BaseException:
                if old_final is not None and old_final.exists() and not final.exists():
                    old_final.rename(final)
                raise
            if old_final is not None and old_final.exists():
                shutil.rmtree(old_final, ignore_errors=True)
            return {
                "updated": current_env.get("spec_hash") != digest,
                "environment": {
                    "python": str(final_python),
                    "venv": str(final),
                    "spec_hash": digest,
                    "marker": str(final_marker),
                    "lock_sha256": lock_digest,
                    "python_version": marker.get("python_version"),
                    "installed_distributions": marker.get(
                        "installed_distributions"),
                    "transactional": True,
                },
            }
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise

    def _validate_dependency_environment(self, pyproject_path: Path,
                                         python_bin: Path, *,
                                         marker_path: Path | None = None,
                                         manifest_version: str | None = None) -> dict:
        if not Path(python_bin).is_file():
            raise LifecycleError(
                f"Deployment runtime interpreter is missing: {python_bin}. Run "
                "./install-sofar-monitor.sh or ./update-sofar-monitor.sh --install.")
        digest, requirements = _dependency_spec(pyproject_path)
        doc = _pyproject_document(pyproject_path)
        project = doc.get("project") if isinstance(doc.get("project"), dict) else {}
        project_name = project.get("name")
        project_version = project.get("version")
        if manifest_version is not None and project_version is not None and \
                str(manifest_version) != str(project_version):
            raise LifecycleError(
                f"Deployment manifest version {manifest_version} does not match "
                f"pyproject version {project_version} in {pyproject_path}")
        measured = self._measure_environment(python_bin, pyproject_path)
        python_version = measured.get("python_version")
        requires_python = project.get("requires-python")
        if not _python_requirement_satisfied(python_version, requires_python):
            raise LifecycleError(
                f"Python {python_version} does not satisfy requires-python "
                f"{requires_python!r} required by {pyproject_path}; install a "
                f"supported Python and recreate the environment")
        distributions = {
            _normalize_dist_name(name): str(version)
            for name, version in (measured.get("distributions") or {}).items()
        }
        lock_path, lock_pins, lock_digest = _lockfile_info(pyproject_path)
        required_pins = _exact_requirement_pins(requirements)
        if lock_path is not None:
            for name, version in required_pins.items():
                locked = lock_pins.get(name)
                if locked is not None and locked != version:
                    raise LifecycleError(
                        f"Dependency lock {lock_path} pins {name}=={locked} but "
                        f"{pyproject_path} requires {name}=={version}; refusing "
                        "an inconsistent lock")
            for name, version in lock_pins.items():
                installed = distributions.get(name)
                if installed != version:
                    raise LifecycleError(
                        f"Installed dependency {name}=={installed or 'missing'} "
                        f"does not match locked {name}=={version} from "
                        f"{lock_path}. Rebuild the deployment environment with "
                        "./install-sofar-monitor.sh or run a clean update.")
        for name, version in required_pins.items():
            installed = distributions.get(name)
            if installed != version:
                raise LifecycleError(
                    f"Installed dependency {name}=={installed or 'missing'} "
                    f"does not match required {name}=={version} from "
                    f"{pyproject_path}. Reinstall dependencies with "
                    "./install-sofar-monitor.sh or ./update-sofar-monitor.sh --install.")
        if project_name:
            normalized = _normalize_dist_name(project_name)
            installed_project = distributions.get(normalized)
            if project_version and installed_project is not None and \
                    installed_project != str(project_version):
                raise LifecycleError(
                    f"Installed project distribution {project_name}=="
                    f"{installed_project} does not match pyproject/manifest "
                    f"version {project_version}; reinstall project metadata")
            if project_version and installed_project is None:
                raise LifecycleError(
                    f"Installed project distribution {project_name} is missing "
                    f"from {python_bin}; reinstall the project metadata for "
                    f"version {project_version}")
        marker, marker_source = self._find_dependency_marker(
            pyproject_path, python_bin, marker_path)
        if marker is None:
            raise LifecycleError(
                f"Dependency state marker is missing for {pyproject_path}. Run "
                "./install-sofar-monitor.sh or ./update-sofar-monitor.sh --install "
                "before starting/activating.")
        if marker.get("source") != "legacy_pyproject_marker":
            if marker.get("spec_hash") != digest:
                raise LifecycleError(
                    "Dependency marker specification hash is stale; reinstall "
                    "dependencies before starting/activating")
            if marker.get("project_version") not in (None, project_version):
                raise LifecycleError(
                    "Dependency marker project version does not match "
                    f"{pyproject_path}; reinstall project metadata")
            if lock_digest is not None and marker.get("lock_sha256") != lock_digest:
                raise LifecycleError(
                    "Dependency marker lock digest does not match the current "
                    "requirements.lock; reinstall dependencies")
            if marker.get("python_version") not in (None, python_version):
                raise LifecycleError(
                    f"Dependency marker Python version {marker.get('python_version')} "
                    f"does not match runtime Python {python_version}")
            recorded = marker.get("installed_distributions")
            if isinstance(recorded, dict):
                normalized_recorded = {
                    _normalize_dist_name(k): str(v) for k, v in recorded.items()
                }
                for name, version in required_pins.items():
                    if name in normalized_recorded and \
                            normalized_recorded[name] != version:
                        raise LifecycleError(
                            "Dependency marker installed distribution version "
                            f"for {name} does not match required {version}")
                if project_name and project_version:
                    recorded_project = normalized_recorded.get(
                        _normalize_dist_name(project_name))
                    if recorded_project is not None and \
                            recorded_project != str(project_version):
                        raise LifecycleError(
                            "Dependency marker project distribution version does "
                            f"not match {project_version}")
        return {
            "spec_hash": digest,
            "lock_sha256": lock_digest,
            "python_version": python_version,
            "installed_distributions": distributions,
            "marker_path": str(marker_source),
            "marker_source": marker.get("source") or "recorded",
        }

    def _validate_deployment_environment(self, manifest: dict) -> dict:
        directory = Path(manifest["deployment_dir"])
        pyproject = directory / "pyproject.toml"
        if not pyproject.is_file():
            raise LifecycleError("Deployment snapshot is missing pyproject.toml")
        environment = manifest.get("environment") if isinstance(
            manifest.get("environment"), dict) else {}
        python_bin = Path(str(environment.get("python") or self.python_bin))
        marker_path = (Path(str(environment["marker"]))
                       if environment.get("marker") else None)
        return self._validate_dependency_environment(
            pyproject, python_bin, marker_path=marker_path,
            manifest_version=manifest.get("version"))

    def _required_dependencies(self, settings=None) -> list[tuple[str, str]]:
        required = [("aiohttp", "core web runtime")]
        if settings is None:
            return required
        try:
            from ari_sofar.devices import (active_communication_interface,
                                           device_has_active_interface)
        except Exception:  # pragma: no cover - import environment failure
            return required
        for device in settings.devices:
            if not device.enabled or not device_has_active_interface(device):
                continue
            interface = active_communication_interface(device)
            if interface is None:
                continue
            if interface.transport == "solarman_v5":
                required.append(("pysolarmanv5",
                                 f"SOLARMAN v5 support for {device.id}"))
            elif interface.transport == "modbus_rtu":
                required.append(("serial",
                                 f"native Modbus RTU support for {device.id}"))
        dedup = {}
        for module, label in required:
            dedup.setdefault(module, label)
        return list(dedup.items())

    def _check_runtime_ready(self, settings=None, manifest: dict | None = None) -> None:
        python_bin = self.python_bin
        pyproject = self.root / "pyproject.toml"
        marker_path = None
        manifest_version = None
        if manifest is not None:
            directory = Path(manifest["deployment_dir"])
            pyproject = directory / "pyproject.toml"
            environment = manifest.get("environment") if isinstance(
                manifest.get("environment"), dict) else {}
            python_bin = Path(str(environment.get("python") or self.python_bin))
            if environment.get("marker"):
                marker_path = Path(str(environment["marker"]))
            manifest_version = manifest.get("version")
        if not python_bin.is_file():
            raise LifecycleError(
                "The local .venv runtime is missing. Dependency installation is "
                "separate from routine startup; run ./install-sofar-monitor.sh "
                "(or ./update-sofar-monitor.sh --install) or follow the README "
                "install instructions.")
        required = self._required_dependencies(settings)
        modules = [module for module, _label in required]
        script = (
            "import importlib.util, json, sys\n"
            "missing = []\n"
            "for name in sys.argv[1:]:\n"
            "    try:\n"
            "        found = importlib.util.find_spec(name) is not None\n"
            "    except Exception:\n"
            "        found = False\n"
            "    if not found:\n"
            "        missing.append(name)\n"
            "print(json.dumps(missing))\n"
        )
        result = _run_command(
            [str(python_bin), "-c", script, *modules],
            env=self._clean_env(), timeout=20)
        if result.returncode != 0:
            detail = (result.stderr.strip() or result.stdout.strip())[-500:]
            raise LifecycleError(
                "Runtime dependencies are not installed in .venv. Run "
                "./install-sofar-monitor.sh or ./update-sofar-monitor.sh --install "
                "(dependencies are never installed by routine start)."
                + (f"\n  {detail}" if detail else ""))
        try:
            missing = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            missing = []
        if missing:
            labels = dict(required)
            details = "; ".join(
                f"{module} ({labels.get(module, 'runtime dependency')})"
                for module in missing)
            hint = (".venv/bin/python -m pip install -e "
                    "'.[solarman,rtu,gateway]'")
            raise LifecycleError(
                f"Missing Python dependency: {details}. Run "
                "./install-sofar-monitor.sh or ./update-sofar-monitor.sh --install "
                f"to install the repository runtime, or run {hint} from {self.root} "
                "in the local virtual environment. Dependencies are never installed "
                "by routine start.")
        if pyproject.is_file():
            self._validate_dependency_environment(
                pyproject, python_bin, marker_path=marker_path,
                manifest_version=manifest_version)

    # ---------------------------------------------------------- process control
    def _inspect_running(self, options: ServiceOptions | None = None) -> dict:
        options = options or self.service_options()
        standalone = self._scan_standalone()
        props = self._systemd_properties()
        systemd_state = props.get("ActiveState", "")
        systemd_active = systemd_state in ("active", "activating", "reloading")
        main_pid = None
        if systemd_active:
            try:
                value = int(props.get("MainPID", "0") or 0)
                main_pid = value if value > 0 else None
            except ValueError:
                main_pid = None
        extra_standalone = [item for item in standalone
                            if item["pid"] != main_pid]
        if systemd_active:
            pid = main_pid or (standalone[0]["pid"] if standalone else None)
            started = self._proc_start_epoch(pid) if pid else None
            return {
                "running": True, "managed_by": "systemd", "service": SERVICE_NAME,
                "pid": pid, "started_at": started,
                "runtime_seconds": (max(0.0, time.time() - started)
                                    if started else None),
                "url": options.url,
                "standalone": extra_standalone,
                "systemd_state": systemd_state,
            }
        if standalone:
            primary = standalone[0]
            started = primary.get("started_at")
            return {
                "running": True, "managed_by": "standalone", "service": None,
                "pid": primary["pid"], "started_at": started,
                "runtime_seconds": (max(0.0, time.time() - started)
                                    if started else None),
                "url": options.url,
                "standalone": standalone,
                "systemd_state": systemd_state or None,
            }
        return {
            "running": False, "managed_by": None, "service": None, "pid": None,
            "started_at": None, "runtime_seconds": None, "url": options.url,
            "standalone": [], "systemd_state": systemd_state or None,
        }

    def _ownership_devices(self):
        settings, _error = self._load_settings_safe()
        if settings is None:
            return []
        try:
            from ari_sofar.devices import device_has_active_interface
            return [device for device in settings.devices
                    if device.enabled and device_has_active_interface(device)]
        except Exception:  # noqa: BLE001
            return []

    def ownership_status(self) -> list[dict]:
        from ari_sofar.web.ownership import owning_process, service_active
        held = []
        for device in self._ownership_devices():
            if service_active(device):
                owner = owning_process(device)
                held.append({"device_id": device.id, "owner": owner})
        return held

    def _disk_control_state(self, options: ServiceOptions | None = None) -> dict:
        paths = self._control_paths(options)
        audit_path = paths["audit"]
        sessions = {}
        physical_counts = {}
        audit_storage_unavailable = None
        if audit_path.is_file():
            try:
                connection = open_sqlite_readonly(
                    audit_path, timeout=5, busy_timeout_ms=5000)
                try:
                    for row in connection.execute(
                            "SELECT session_id, device_id, status, started_at, finished_at "
                            "FROM control_sessions"):
                        sessions[row[0]] = {
                            "session_id": row[0], "device_id": row[1],
                            "status": row[2], "started_at": row[3],
                            "finished_at": row[4],
                        }
                    try:
                        for row in connection.execute(
                                "SELECT session_id, COUNT(*), "
                                "COALESCE(SUM(physical_transmission),0) "
                                "FROM physical_commands GROUP BY session_id"):
                            physical_counts[row[0]] = {
                                "commands": int(row[1]),
                                "physical_commands": int(row[2]),
                            }
                    except sqlite3.Error:
                        physical_counts = {}
                finally:
                    connection.close()
            except ReadOnlySqliteUnavailable as exc:
                sessions = {}
                audit_storage_unavailable = exc.reason
            except sqlite3.Error:
                sessions = {}
                audit_storage_unavailable = "sqlite_read_only_inspection_failed"
        captures = []
        candidates = []
        captures_dir = paths["captures_dir"]
        if captures_dir.is_dir():
            candidates.extend(sorted(captures_dir.glob("*.json")))
        if paths["legacy_capture"].is_file():
            candidates.append(paths["legacy_capture"])
        unresolved = []
        active_sessions = []
        stale = []
        seen_unresolved = set()
        for path in candidates:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                unresolved.append({
                    "path": str(path), "reason": f"unreadable recovery capture: {exc}",
                })
                continue
            if not isinstance(payload, dict):
                unresolved.append({
                    "path": str(path),
                    "reason": "invalid recovery capture: JSON value must be an object",
                })
                continue
            capture_audit_id = payload.get("audit_session_id")
            session_id = payload.get("session_id")
            device_id = payload.get("device_id")
            audit = sessions.get(capture_audit_id)
            if audit is None or audit.get("status") == "in_progress":
                key = capture_audit_id or session_id or str(path)
                if key not in seen_unresolved:
                    seen_unresolved.add(key)
                    unresolved.append({
                        "session_id": session_id,
                        "audit_session_id": capture_audit_id,
                        "device_id": device_id,
                        "path": str(path),
                        "reason": ("recovery capture has no finished restoration "
                                   "audit session" if audit is not None else
                                   "recovery capture has no matching audit session"),
                    })
                captures.append(payload)
        for session_id, session in sessions.items():
            if session.get("status") != "in_progress":
                continue
            counts = physical_counts.get(session_id, {})
            item = {
                "session_id": session_id,
                "device_id": session.get("device_id"),
                "status": session.get("status"),
                "started_at": session.get("started_at"),
                "source": "audit",
                "physical_transmission": bool(counts.get("physical_commands", 0)),
            }
            if counts.get("commands", 0) > 0:
                key = session_id
                if key not in seen_unresolved:
                    seen_unresolved.add(key)
                    unresolved.append({**item,
                                       "reason": "in-progress session has physical command evidence"})
                active_sessions.append(item)
            else:
                stale.append(item)
        return {
            "active_sessions": active_sessions,
            "stale_sessions": stale,
            "unresolved_restorations": unresolved,
            "audit_storage_available": audit_storage_unavailable is None,
            "audit_storage_unavailable_reason": audit_storage_unavailable,
        }

    def _live_control_state(self, options: ServiceOptions) -> dict:
        settings, error = self._load_settings_safe()
        if settings is None:
            raise LifecycleError(f"Cannot load configuration for control check: {error}")
        active_sessions = []
        unresolved = []
        errors = []
        for device in settings.devices:
            try:
                payload = self.http_json(
                    options,
                    f"/api/v1/ems/devices/{device.id}/control", timeout=3.0)
            except LifecycleError as exc:
                errors.append(f"{device.id}: {exc}")
                continue
            if not isinstance(payload, dict):
                errors.append(f"{device.id}: invalid live control status payload")
                continue
            manual = payload.get("manual_research") if isinstance(
                payload.get("manual_research"), dict) else {}
            active = bool(payload.get("session_active") or
                          manual.get("session_active"))
            session = manual.get("session") or payload.get("session") or {}
            restoration = manual.get("restoration") or payload.get("restoration") or {}
            requires = bool(
                restoration.get("required") or
                session.get("recovery_requires_reconciliation") or
                restoration.get("recovery_requires_reconciliation"))
            item = {
                "session_id": session.get("session_id") or payload.get("session_id"),
                "device_id": device.id,
                "status": session.get("status") or ("active" if active else "inactive"),
                "source": "live",
                "restoration_required": requires,
                "recovery_requires_reconciliation": bool(
                    session.get("recovery_requires_reconciliation")),
            }
            if active:
                active_sessions.append(item)
            if requires:
                unresolved.append({
                    **item,
                    "reason": ("active control session has restoration outstanding"
                               if active else
                               "viewer reports restoration outstanding without an active session"),
                })
        return {
            "active_sessions": active_sessions,
            "unresolved_restorations": unresolved,
            "errors": errors,
        }

    def assess_control_state(self, options: ServiceOptions, *,
                             running_instance: dict | None = None) -> dict:
        instance = running_instance if running_instance is not None else self._inspect_running(options)
        if instance.get("running"):
            # The running Viewer owns the control databases. Query its
            # authoritative live control API; never open its audit database
            # independently while it is running.
            live = self._live_control_state(options)
            return {
                "active_sessions": live["active_sessions"],
                "unresolved_restorations": live["unresolved_restorations"],
                "stale_sessions": [],
                "live_errors": live["errors"],
            }
        disk = self._disk_control_state(options)
        return {
            "active_sessions": disk["active_sessions"],
            "unresolved_restorations": disk["unresolved_restorations"],
            "stale_sessions": disk["stale_sessions"],
            "live_errors": [],
        }

    def _assert_safe_to_stop(self, options: ServiceOptions, instance: dict) -> None:
        state = self.assess_control_state(options, running_instance=instance)
        if state["live_errors"]:
            raise LifecycleError(
                "Cannot verify active physical control sessions through the viewer API: "
                + "; ".join(state["live_errors"]) +
                ". Shutdown refused; no process was terminated.")
        if state["unresolved_restorations"] or state["active_sessions"]:
            details = []
            for item in state["unresolved_restorations"]:
                details.append(
                    f"{item.get('device_id') or 'unknown device'} session "
                    f"{item.get('session_id') or '?'}: {item.get('reason')}")
            for item in state["active_sessions"]:
                details.append(
                    f"{item.get('device_id') or 'unknown device'} active session "
                    f"{item.get('session_id') or '?'}")
            raise LifecycleError(
                "Refusing shutdown: active or unresolved physical control session "
                "requires operator reconciliation/restoration first. "
                + "; ".join(dict.fromkeys(details)))

    def _verify_acquisition(self, options: ServiceOptions, *,
                            allow_degraded: bool | None = None) -> dict:
        if allow_degraded is None:
            allow_degraded = str(self.env.get(
                "ARI_SOFAR_ALLOW_DEGRADED_READINESS", "")).lower() in (
                    "1", "true", "yes")
        deadline = time.monotonic() + max(0.2, min(self.start_timeout, 30.0))
        statuses: dict[str, dict] = {}
        last_transient_error = None
        while True:
            try:
                payload = self.http_json(
                    options, "/api/v1/devices", timeout=3.0)
            except LifecycleError as exc:
                if "Viewer API unavailable" not in str(exc) or \
                        time.monotonic() >= deadline:
                    raise
                last_transient_error = str(exc)
                self.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
                continue
            devices = payload.get("devices")
            if not isinstance(devices, list):
                raise LifecycleError("Viewer device API returned an unexpected payload")
            workers = set(payload.get("workers") or [])
            settings, settings_error = self._load_settings_safe()
            if settings is None:
                raise LifecycleError(
                    "Acquisition readiness cannot load device settings: "
                    + str(settings_error or "unknown configuration error"))
            expected = []
            try:
                from ari_sofar.devices import device_has_active_interface
                expected = [device.id for device in settings.devices
                            if device.enabled and
                            device_has_active_interface(device)
                            and device.address and
                            device.address != "SET_LOCALLY"]
            except Exception as exc:  # noqa: BLE001
                raise LifecycleError(
                    f"Acquisition readiness cannot inspect configured devices: "
                    f"{type(exc).__name__}: {exc}") from exc
            if not expected:
                raise LifecycleError(
                    "Acquisition readiness found no enabled configured "
                    "acquisition devices to verify")
            configured = {item.get("id") for item in devices}
            if expected and not configured.intersection(expected):
                raise LifecycleError(
                    "Configured acquisition devices are not exposed by the viewer")
            hard_failures = []
            pending = False
            transient_error = None
            statuses = {}
            for device_id in expected:
                if device_id not in workers:
                    hard_failures.append(
                        f"acquisition worker for {device_id} did not start")
                    continue
                try:
                    acquisition = self.http_json(
                        options,
                        f"/api/v1/devices/{device_id}/acquisition", timeout=2.0)
                except LifecycleError as exc:
                    if "Viewer API unavailable" not in str(exc) or \
                            time.monotonic() >= deadline:
                        raise LifecycleError(
                            f"Acquisition status for {device_id} is unavailable: "
                            f"{exc}") from exc
                    transient_error = (
                        f"Acquisition status for {device_id} is unavailable: "
                        f"{exc}")
                    last_transient_error = transient_error
                    pending = True
                    continue
                if not isinstance(acquisition, dict):
                    hard_failures.append(
                        f"acquisition worker for {device_id} returned an invalid state")
                    continue
                actual = acquisition.get("actual")
                statuses[device_id] = {
                    "actual": actual,
                    "worker_started": True,
                    "requested": acquisition.get("requested"),
                    "error": acquisition.get("error"),
                    "error_category": acquisition.get("error_category"),
                }
                if actual == "online":
                    updated_at = acquisition.get("updated_at")
                    if not isinstance(updated_at, str) or not updated_at.strip():
                        hard_failures.append(
                            f"device {device_id} acquisition online state is "
                            "missing a fresh updated_at timestamp")
                        continue
                    try:
                        observed = datetime.fromisoformat(
                            updated_at.strip().replace("Z", "+00:00"))
                        if observed.tzinfo is None:
                            observed = observed.replace(tzinfo=timezone.utc)
                        age_s = (datetime.now(timezone.utc) -
                                 observed.astimezone(timezone.utc)).total_seconds()
                        max_age_s = max(30.0, self.start_timeout * 2.0)
                        if age_s > max_age_s:
                            statuses[device_id]["stale"] = True
                            statuses[device_id]["age_s"] = round(age_s, 3)
                            pending = True
                            continue
                    except ValueError:
                        hard_failures.append(
                            f"device {device_id} acquisition online state has "
                            "an invalid updated_at timestamp")
                        continue
                    continue
                if actual in ("offline", "paused"):
                    hard_failures.append(
                        f"device {device_id} acquisition is {actual}"
                        + (f" ({acquisition.get('error')})"
                           if acquisition.get("error") else ""))
                    continue
                # Worker exists but has not completed a fresh online cycle yet
                # (for example resuming/connecting): wait bounded, then fail.
                pending = True
                statuses[device_id]["ready"] = False
            if not hard_failures and not pending:
                for entry in statuses.values():
                    entry["ready"] = True
                return {
                    "devices": statuses,
                    "ready": True,
                    "degraded": False,
                    "allow_degraded": bool(allow_degraded),
                }
            if transient_error and time.monotonic() >= deadline:
                raise LifecycleError(transient_error)
            if hard_failures or pending:
                if hard_failures and allow_degraded:
                    for entry in statuses.values():
                        entry["ready"] = entry.get("actual") == "online"
                    return {
                        "devices": statuses,
                        "ready": False,
                        "degraded": True,
                        "allow_degraded": True,
                        "reasons": hard_failures,
                    }
                if hard_failures:
                    raise LifecycleError(
                        "Acquisition readiness failed: " +
                        "; ".join(dict.fromkeys(hard_failures)))
                if time.monotonic() >= deadline:
                    details = "; ".join(
                        f"{device_id}={entry.get('actual')}"
                        for device_id, entry in statuses.items()
                        if entry.get("actual") != "online")
                    raise LifecycleError(
                        "Expected acquisition devices did not become online "
                        f"within {self.start_timeout:g}s: "
                        f"{details or last_transient_error or 'no state'}")
                self.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

    def _launch_standalone(self, manifest: dict, options: ServiceOptions):
        self._validate_active_deployment(manifest)
        launcher = self._ensure_launcher()
        logs = self.state_dir / "logs"
        try:
            logs.mkdir(mode=0o700, parents=True, exist_ok=True)
            log_path = logs / "standalone.log"
            log = open(log_path, "ab", buffering=0)
        except OSError as exc:
            raise LifecycleError(
                f"Cannot open standalone service log: {exc}") from exc
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
        command = [str(self.python_bin), str(launcher["path"]),
                   "--root", str(self.root), "--config", str(self.config_path),
                   "--host", options.host, "--port", str(options.port)]
        if options.ems_config:
            command.extend(["--ems-config", options.ems_config])
        env = self._launcher_env()
        try:
            process = subprocess.Popen(
                command, cwd=str(self.state_dir), env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                start_new_session=True, close_fds=True)
        except OSError as exc:
            log.close()
            raise LifecycleError(
                f"Cannot launch standalone service: {exc}") from exc
        log.close()
        _safe_json(self.state_dir / "standalone.json", {
            "pid": process.pid,
            "started_at": _utc_now(),
            "config": str(self.config_path),
            "deployment_id": manifest.get("deployment_id"),
        })
        return process, log_path

    def _stop_locked(self, options: ServiceOptions, instance: dict) -> dict:
        if not instance.get("running"):
            held = self.ownership_status()
            if held:
                detail = ", ".join(
                    f"{item['device_id']} (pid {(item.get('owner') or {}).get('pid', '?')})"
                    for item in held)
                raise LifecycleError(
                    "No managed viewer process is running, but local acquisition "
                    f"ownership remains held: {detail}. Unrelated processes were not "
                    "terminated.")
            pid_file = self.state_dir / "standalone.json"
            if pid_file.exists():
                pid_file.unlink(missing_ok=True)
            return {"stopped": True, "was_running": False, "pid": None}
        self._assert_safe_to_stop(options, instance)
        pid = instance.get("pid")
        if instance.get("managed_by") == "systemd":
            # The subprocess wait must outlive systemd's own TimeoutStopSec
            # plus a margin so systemd can report its real result instead of
            # our wrapper timing out first.
            systemctl_timeout = max(
                10.0, self.stop_timeout,
                self.systemd_stop_timeout + STOP_TIMEOUT_MARGIN_S)
            result = self._systemctl("stop", SERVICE_NAME,
                                     timeout=systemctl_timeout)
            if result.returncode != 0:
                raise LifecycleError(
                    "systemctl stop failed: "
                    + (result.stderr.strip() or result.stdout.strip()))
        else:
            targets = [item["pid"] for item in instance.get("standalone") or []]
            if pid and pid not in targets:
                targets.insert(0, pid)
            for target_pid in dict.fromkeys(targets):
                match = self._app_cmdline_match(target_pid)
                if match is None:
                    continue
                try:
                    os.kill(target_pid, signal.SIGTERM)
                except ProcessLookupError:
                    continue
                except OSError as exc:
                    raise LifecycleError(
                        f"Cannot terminate PID {target_pid}: {exc}") from exc
        deadline = time.monotonic() + self.stop_timeout
        while time.monotonic() < deadline:
            current = self._inspect_running(options)
            if not current.get("running"):
                if not self.ownership_status():
                    break
            self.sleep(min(0.15, max(0.0, deadline - time.monotonic())))
        else:
            current = self._inspect_running(options)
            if current.get("running"):
                raise LifecycleError(
                    f"Application PID {current.get('pid')} did not stop gracefully "
                    f"within {self.stop_timeout:g}s. No additional process was killed.")
        held = self.ownership_status()
        if held:
            detail = ", ".join(
                f"{item['device_id']} (pid {(item.get('owner') or {}).get('pid', '?')})"
                for item in held)
            raise LifecycleError(
                "Application stopped but local acquisition ownership is still held: "
                + detail)
        (self.state_dir / "standalone.json").unlink(missing_ok=True)
        return {"stopped": True, "was_running": True, "pid": pid}

    def _start_locked(self, options: ServiceOptions, *,
                      use_active_deployment=False) -> dict:
        if not use_active_deployment:
            active = self._load_active()
            # Strict config validation happens before any deployment pointer
            # change (DEP-06 fail-closed).
            self.validate_configuration(options, require_ready=False)
            manifest = self.ensure_deployment_from_working_tree()
            active = self._load_active()
            if active.get("current", {}).get("deployment_id") != manifest.get("deployment_id"):
                raise LifecycleError("Failed to activate prepared local deployment")
        else:
            active = self._load_active()
            manifest = active.get("current")
            if not manifest or not self._deployment_dir(manifest):
                raise LifecycleError("No active deployment snapshot is available")
        self._validate_active_deployment(manifest)
        self._validate_deployment_environment(manifest)
        self._check_control_unresolved_only(options)
        current_db_schema = self._current_database_schema()
        target_schema = manifest.get("schema_version")
        if (isinstance(target_schema, int) and current_db_schema is not None and
                current_db_schema > target_schema):
            raise LifecycleError(
                f"Cannot start deployment supporting schema v{target_schema}: "
                f"configured database is schema v{current_db_schema}")
        self.preflight(options, manifest=manifest)
        if self.systemd_available():
            self.ensure_systemd_unit(options)
            result = self._systemctl("start", SERVICE_NAME, timeout=30)
            if result.returncode != 0:
                raise LifecycleError(
                    "systemctl start failed: "
                    + (result.stderr.strip() or result.stdout.strip()))
            try:
                ready = self._wait_ready(options, manifest.get("deployment_id"))
                acquisition = self._verify_acquisition(options)
            except LifecycleError:
                self._systemctl("stop", SERVICE_NAME, timeout=30)
                raise
            prune = self._prune_deployments()
            pid = self._inspect_running(options).get("pid")
            return {"started": True, "already_running": False,
                    "managed_by": "systemd", "pid": pid, "url": options.url,
                    "deployment": manifest, "ready": ready,
                    "acquisition": acquisition, "pruning": prune}
        process, log_path = self._launch_standalone(manifest, options)
        try:
            ready = self._wait_ready(options, manifest.get("deployment_id"))
            acquisition = self._verify_acquisition(options)
        except LifecycleError as exc:
            with contextlib.suppress(OSError):
                os.kill(process.pid, signal.SIGTERM)
            with contextlib.suppress(Exception):
                process.wait(timeout=5)
            tail = ""
            with contextlib.suppress(OSError):
                tail = "\n".join(log_path.read_text(
                    encoding="utf-8", errors="replace").splitlines()[-8:])
            raise LifecycleError(f"{exc}" + (f"\nRecent log:\n{tail}" if tail else "")) from exc
        prune = self._prune_deployments()
        return {"started": True, "already_running": False,
                "managed_by": "standalone", "pid": process.pid,
                "url": options.url, "deployment": manifest, "ready": ready,
                "acquisition": acquisition, "pruning": prune}

    def _check_control_unresolved_only(self, options: ServiceOptions) -> None:
        disk = self._disk_control_state(options)
        if disk["unresolved_restorations"]:
            details = "; ".join(
                f"{item.get('device_id') or 'unknown device'} session "
                f"{item.get('session_id') or '?'}: {item.get('reason')}"
                for item in disk["unresolved_restorations"])
            raise LifecycleError(
                "Refusing to start: unresolved physical restoration is outstanding. "
                + details)

    # ------------------------------------------------------- permissions
    def _default_private_paths(self, extra_paths=None) -> list[Path]:
        paths: list[Path] = [self.config_path]
        try:
            database = self._config_database_path()
        except LifecycleError:
            database = None
        ems_database = None
        try:
            raw = self._raw_config()
            service = raw.get("service") if isinstance(raw, dict) else None
            if isinstance(service, dict) and service.get("ems_config"):
                ems_candidate = Path(os.path.expandvars(
                    str(service["ems_config"]))).expanduser()
                if not ems_candidate.is_absolute():
                    ems_candidate = self.config_path.parent / ems_candidate
                if ems_candidate.is_file():
                    ems_data = tomllib.loads(
                        ems_candidate.read_text(encoding="utf-8"))
                    ems_name = ((ems_data.get("ems") or {}).get("database")
                                if isinstance(ems_data.get("ems"), dict)
                                else None)
                    if ems_name:
                        candidate = Path(os.path.expandvars(
                            str(ems_name))).expanduser()
                        if not candidate.is_absolute():
                            candidate = ems_candidate.parent / candidate
                        ems_database = candidate.resolve()
        except (LifecycleError, OSError, ValueError):
            pass
        collected = private_paths_for_config(
            self.config_path, state_dir=self.state_dir,
            database=database, ems_database=ems_database)
        paths.extend(collected)
        if database is not None:
            parent = database.parent
            for name in ("ari-sofar-control-audit.sqlite",
                         "ari-sofar-system-log.sqlite",
                         "ari-sofar-ems.sqlite"):
                base = str(parent / name)
                for suffix in ("", "-wal", "-shm", "-journal"):
                    candidate = Path(base + suffix)
                    if candidate.exists():
                        paths.append(candidate)
            captures = parent / "control-recovery-snapshots"
            if captures.is_dir():
                paths.append(captures)
                paths.extend(sorted(captures.rglob("*")))
        for backup in sorted(self.config_path.parent.glob(
                f"{self.config_path.name}.bak*")):
            paths.append(backup)
        log_file = self.env.get("ARI_SOFAR_LOG_FILE")
        if log_file:
            log_path = Path(os.path.expandvars(str(log_file))).expanduser()
            paths.append(log_path)
            for backup in sorted(log_path.parent.glob(log_path.name + ".*")):
                paths.append(backup)
        for item in extra_paths or ():
            paths.append(Path(os.path.expandvars(str(item))).expanduser())
        seen: set[str] = set()
        result: list[Path] = []
        for item in paths:
            key = str(item)
            if key not in seen:
                seen.add(key)
                result.append(item)
        return result

    def _permission_paths(self, paths=None) -> list[Path]:
        if paths:
            result: list[Path] = []
            seen: set[str] = set()
            for item in paths:
                path = Path(os.path.expandvars(str(item))).expanduser()
                key = str(path)
                if key not in seen:
                    seen.add(key)
                    result.append(path)
            return result
        return self._default_private_paths()

    def audit_permissions(self, paths=None) -> dict:
        """Read-only owner-only permission audit of private paths."""
        return audit_permissions(self._permission_paths(paths))

    def remediate_permissions(self, paths=None, *, confirm: bool = False) -> dict:
        """Tighten private paths only when explicitly confirmed."""
        return remediate_permissions(
            self._permission_paths(paths), confirm=bool(confirm))

    # --------------------------------------------------------------- commands
    def start(self) -> dict:
        with self.operation_lock():
            self.initialize_config_files()
            options = self.service_options()
            instance = self._inspect_running(options)
            if instance["running"]:
                return {
                    "started": False, "already_running": True,
                    "pid": instance.get("pid"), "url": instance.get("url", options.url),
                    "managed_by": instance.get("managed_by"),
                    "deployment": self._load_active().get("current"),
                }
            return self._start_locked(options)

    def stop(self) -> dict:
        with self.operation_lock():
            options = self.service_options()
            instance = self._inspect_running(options)
            return self._stop_locked(options, instance)

    def restart(self) -> dict:
        with self.operation_lock():
            self.initialize_config_files()
            options = self.service_options()
            self.validate_configuration(options, require_ready=False)
            instance = self._inspect_running(options)
            was_running = bool(instance["running"])
            active_manifest = self._load_active().get("current")
            # Fail closed before stopping a running service if the
            # authoritative live database schema is unavailable or incompatible.
            if was_running:
                current_db_schema = self._live_database_schema(
                    options, instance, active_manifest)
                if active_manifest:
                    self._check_schema_compatibility(
                        active_manifest, current_db_schema, phase="restart")
                self._assert_safe_to_stop(options, instance)
                self._stop_locked(options, instance)
            # Final validation after the Viewer is verified stopped/quiescent.
            current_db_schema = self._quiescent_database_schema(options)
            if active_manifest:
                self._check_schema_compatibility(
                    active_manifest, current_db_schema, phase="restart")
            return self._start_locked(options)

    def _format_runtime(self, seconds) -> str:
        if seconds is None:
            return "unknown"
        seconds = int(max(0, seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours}h {minutes}m {secs}s"
        if minutes:
            return f"{minutes}m {secs}s"
        return f"{secs}s"

    def _probe_gateway(self, address: str, port: int, timeout=0.25) -> bool:
        try:
            with socket.create_connection((address, int(port)), timeout=timeout):
                return True
        except (OSError, ValueError, OverflowError):
            return False

    def _communication_interfaces(self, settings) -> list[dict]:
        if settings is None:
            return []
        try:
            from ari_sofar.devices import (active_communication_interface,
                                           configured_interfaces)
        except Exception:  # noqa: BLE001
            return []
        result = []
        for device in settings.devices:
            active = active_communication_interface(device)
            if active is None:
                continue
            entry = {
                "device_id": device.id,
                "device_name": device.name,
                "enabled": bool(device.enabled),
                "interface_id": active.id,
                "transport": active.transport,
                "address": active.address,
                "port": active.port,
                "gateway_channel": active.gateway_channel or None,
                "selected": True,
                "state": "configured" if device.enabled else "disabled",
            }
            if active.transport == "remote_rtu" and device.enabled:
                entry["gateway_reachable"] = self._probe_gateway(
                    str(active.address), int(active.port or 8443))
                entry["gateway_state"] = (
                    "reachable" if entry["gateway_reachable"] else "unreachable")
            elif active.transport == "modbus_rtu" and device.enabled:
                candidate = str(active.address or "")
                entry["serial_device_present"] = bool(
                    candidate and Path(candidate).exists())
            result.append(entry)
        return result

    def _compatibility_matrix(self) -> dict:
        from ari_sofar.compatibility import matrix
        return matrix()

    def status(self) -> dict:
        options = self.service_options()
        instance = self._inspect_running(options)
        settings, config_error = self._load_settings_safe()
        active = self._load_active()
        running_version = None
        running_application = None
        api_devices = {}
        api_error = None
        if instance["running"]:
            try:
                running_version = self.http_json(options, "/api/v1/version", timeout=1.5)
                try:
                    running_application = self.http_json(
                        options, "/api/v1/application", timeout=1.5)
                except LifecycleError:
                    running_application = None
                registry = self.http_json(options, "/api/v1/devices", timeout=2.0)
                for item in registry.get("devices") or []:
                    if isinstance(item, dict) and item.get("id"):
                        api_devices[item["id"]] = item
            except LifecycleError as exc:
                api_error = str(exc)
        control = self.assess_control_state(options, running_instance=instance)
        enabled = self._unit_enabled(options)
        systemd = self.systemd_available()
        devices = []
        if settings is not None:
            for device in settings.devices:
                try:
                    from ari_sofar.devices import (active_communication_interface,
                                                   device_has_active_interface)
                    active_iface = active_communication_interface(device)
                    interface_id = active_iface.id if active_iface else None
                    transport = active_iface.transport if active_iface else None
                    address = active_iface.address if active_iface else None
                    port = active_iface.port if active_iface else None
                    has_active = device_has_active_interface(device)
                except Exception:  # noqa: BLE001
                    interface_id = transport = address = port = None
                    has_active = False
                api_item = api_devices.get(device.id) or {}
                acquisition = api_item.get("acquisition") or (
                    {"actual": "unavailable"} if instance["running"] else
                    {"actual": "not_running"})
                communication = api_item.get("communication") or {}
                devices.append({
                    "id": device.id,
                    "name": device.name,
                    "enabled": bool(device.enabled),
                    "catalogue": device.catalogue,
                    "active_interface": interface_id,
                    "transport": transport,
                    "address": address,
                    "port": port,
                    "has_active_interface": bool(has_active),
                    "acquisition": {
                        "requested": acquisition.get("requested"),
                        "actual": acquisition.get("actual"),
                        "error": acquisition.get("last_error") or acquisition.get("error"),
                    },
                    "communication_state": communication.get(
                        "state", "not_running" if not instance["running"] else "unknown"),
                    "last_success_at": communication.get("last_success_at"),
                })
        interfaces = self._communication_interfaces(settings)
        for entry in interfaces:
            api_item = api_devices.get(entry["device_id"]) or {}
            communication = api_item.get("communication") or {}
            if communication.get("state"):
                entry["state"] = communication["state"]
        tunnel_props = self._systemd_properties(options.tunnel_unit)
        tunnel = {
            "unit": options.tunnel_unit,
            "configured": (self._unit_path().parent / options.tunnel_unit).exists(),
            "active": tunnel_props.get("ActiveState") == "active",
            "state": tunnel_props.get("ActiveState") or "unavailable",
        }
        automatic_startup_audit = self._automatic_startup_audit(options, enabled)
        gateways = [entry for entry in interfaces
                    if entry["transport"] == "remote_rtu"]
        application = running_application or {}
        current_active = active.get("current") if isinstance(active, dict) else None
        local_branch = (current_active or {}).get("branch") if current_active else None
        from ari_sofar.revision import repository_revision
        repo = repository_revision(self.root,
                                   options.branch or local_branch)
        manifest = active.get("current")
        return {
            "application": {
                "running": bool(instance["running"]),
                "managed_by": instance.get("managed_by"),
                "pid": instance.get("pid"),
                "runtime_seconds": instance.get("runtime_seconds"),
                "runtime": self._format_runtime(instance.get("runtime_seconds")),
                "url": instance.get("url", options.url),
                "version": (running_version or {}).get("version")
                if instance["running"] else None,
                "running_revision": application.get("running_revision")
                if instance["running"] else None,
                "running_branch": application.get("running_branch")
                if instance["running"] else None,
                "running_dirty": application.get("running_dirty")
                if instance["running"] else None,
                "deployment_id": application.get("deployment_id")
                if instance["running"] else (manifest or {}).get("deployment_id"),
                "api_error": api_error,
            },
            "automatic_startup": {
                "enabled": enabled,
                "systemd_available": systemd,
                "unit": str(self._unit_path()),
                "unit_present": self._unit_path().is_file(),
                "configured": options.auto_start,
                "configured_explicit": options.auto_start_explicit,
                **automatic_startup_audit,
            },
            "revisions": {
                "running": application.get("running_revision")
                if instance["running"] else None,
                "installed_deployment": {
                    "revision": (manifest or {}).get("revision"),
                    "branch": (manifest or {}).get("branch"),
                    "dirty": (manifest or {}).get("dirty"),
                    "version": (manifest or {}).get("version"),
                    "deployment_id": (manifest or {}).get("deployment_id"),
                },
                "local_repository_revision": repo["local_repository_revision"],
                "local_repository_branch": repo["local_repository_branch"],
                "upstream_revision": repo["upstream_revision"],
                "upstream_ref": repo["upstream_ref"],
            },
            "devices": devices,
            "active_interfaces": interfaces,
            "gateway_and_tunnel": {
                "tunnel": tunnel,
                "tunnel_units": automatic_startup_audit["tunnel_units"],
                "tunnel_unit_drift": automatic_startup_audit["tunnel_unit_drift"],
                "gateways": gateways,
            },
            "deployments": self._deployments_summary(),
            "compatibility": self._compatibility_matrix(),
            "control": control,
            "config_error": config_error,
            "config_path": str(self.config_path),
        }

    def print_status(self, payload: dict) -> str:
        app = payload["application"]
        lines = []
        state = "running" if app["running"] else "stopped"
        detail = f" ({app['managed_by']})" if app.get("managed_by") else ""
        lines.append(f"Application: {state}{detail}")
        if app["running"]:
            lines.append(f"  PID: {app.get('pid')} · runtime {app.get('runtime')}")
            lines.append(f"  Version: {app.get('version') or '—'}")
            lines.append(f"  Running commit: {app.get('running_revision') or 'unmanaged'}"
                         + (" (dirty snapshot)" if app.get("running_dirty") else ""))
            if app.get("running_branch"):
                lines.append(f"  Running branch: {app.get('running_branch')}")
            lines.append(f"  Viewer: {app.get('url')}")
            if app.get("api_error"):
                lines.append(f"  Viewer API: {app['api_error']}")
        else:
            installed = payload["revisions"]["installed_deployment"]
            lines.append(f"  Deployed snapshot: {installed.get('version') or '—'} · "
                         f"{installed.get('revision') or 'unmanaged'}")
        startup = payload["automatic_startup"]
        auto = "enabled" if startup["enabled"] else "disabled"
        if not startup["systemd_available"]:
            auto += " (systemd user service unavailable)"
        lines.append(f"Automatic startup: {auto}")
        revisions = payload["revisions"]
        lines.append(
            f"Revisions: running={revisions.get('running') or '—'} · "
            f"local={revisions.get('local_repository_revision') or '—'} · "
            f"upstream({revisions.get('upstream_ref') or '—'})="
            f"{revisions.get('upstream_revision') or '—'}")
        if payload.get("config_error"):
            lines.append(f"Configuration error: {payload['config_error']}")
        lines.append("Configured inverters:")
        if not payload["devices"]:
            lines.append("  none loaded")
        for device in payload["devices"]:
            acquisition = device["acquisition"]
            lines.append(
                f"  {device['id']} ({device['name']}): "
                f"{'enabled' if device['enabled'] else 'disabled'} · "
                f"acquisition={acquisition.get('actual') or '—'} · "
                f"interface={device.get('active_interface') or 'none'}"
                + (f" ({device.get('transport')} {device.get('address')}"
                   f":{device.get('port')})" if device.get("port") else
                   (f" ({device.get('transport')} {device.get('address')})"
                    if device.get("address") else "")))
        lines.append("Active communication interfaces:")
        if not payload["active_interfaces"]:
            lines.append("  none")
        for entry in payload["active_interfaces"]:
            extra = ""
            if entry["transport"] == "remote_rtu":
                extra = f" · gateway {entry.get('gateway_state', 'unknown')}"
            elif entry["transport"] == "modbus_rtu":
                extra = (" · serial device present" if entry.get("serial_device_present")
                         else " · serial device absent")
            lines.append(
                f"  {entry['device_id']}: {entry['interface_id']} · "
                f"{entry['transport']} {entry.get('address') or '—'}"
                f"{':' + str(entry.get('port')) if entry.get('port') else ''} · "
                f"{entry.get('state')}{extra}")
        control = payload["control"]
        lines.append("Physical control sessions:")
        if not control["active_sessions"]:
            lines.append("  no active sessions")
        for item in control["active_sessions"]:
            lines.append(f"  {item.get('device_id')}: session {item.get('session_id')} "
                         f"({item.get('status')}, {item.get('source')})")
        for item in control.get("stale_sessions") or []:
            lines.append(f"  {item.get('device_id')}: stale in-progress preparation "
                         f"session {item.get('session_id')} (no physical command evidence)")
        lines.append("Outstanding restoration:")
        if not control["unresolved_restorations"]:
            lines.append("  none")
        for item in control["unresolved_restorations"]:
            lines.append(f"  {item.get('device_id')}: {item.get('session_id')} — "
                         f"{item.get('reason')}")
        for error in control.get("live_errors") or []:
            lines.append(f"  control check unavailable: {error}")
        tunnel = payload["gateway_and_tunnel"]["tunnel"]
        tunnels = f"{tunnel['unit']}: {tunnel.get('state')}"
        gateways = payload["gateway_and_tunnel"]["gateways"]
        if gateways:
            gateways_text = ", ".join(
                f"{g['device_id']}/{g['interface_id']}: {g.get('gateway_state', 'unknown')}"
                for g in gateways)
        else:
            gateways_text = "none configured"
        lines.append(f"Tunnel/gateways: {tunnels} · {gateways_text}")
        startup_warnings = startup.get("contradictions") or []
        if startup.get("linger_required"):
            linger = startup.get("linger") or {}
            state = ("enabled" if linger.get("enabled") else
                     "unknown" if not linger.get("checked") else "disabled")
            lines.append(f"Systemd user linger: {state}")
        for warning in startup_warnings:
            lines.append(f"Startup warning: {warning}")
        drift = payload.get("gateway_and_tunnel", {}).get("tunnel_unit_drift") or []
        if drift:
            lines.append("Tunnel unit drift: " + ", ".join(drift))
        return "\n".join(lines)

    # ------------------------------------------------------------------ update
    def _git_branch(self) -> str:
        result = self._git("symbolic-ref", "--quiet", "--short", "HEAD")
        branch = result.stdout.strip()
        if result.returncode != 0 or not branch:
            raise LifecycleError("Repository is not on a named branch; update refused")
        return branch

    def _git_clean(self) -> None:
        result = self._git("status", "--porcelain", "--untracked-files=normal")
        if result.returncode != 0:
            raise LifecycleError("Cannot inspect Git working tree: " + result.stderr.strip())
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        if lines:
            preview = "\n  ".join(lines[:20])
            raise LifecycleError(
                "Local modifications conflict with a safe update; commit, stash or "
                "remove them first. No reset or overwrite was performed:\n  " + preview)

    def _target_revision(self, branch: str, fetch: bool) -> str:
        if fetch:
            result = self._git("fetch", "--prune", "origin", timeout=120)
            if result.returncode != 0:
                raise LifecycleError(
                    "git fetch failed: " + (result.stderr.strip() or result.stdout.strip()))
        result = self._git("rev-parse", "--verify", f"origin/{branch}")
        if result.returncode != 0:
            raise LifecycleError(
                f"Upstream branch origin/{branch} is not available after fetch")
        target = result.stdout.strip()
        if not target:
            raise LifecycleError(f"Upstream branch origin/{branch} did not resolve")
        return target

    def _fast_forward_repository(self, target: str) -> None:
        head = self._git("rev-parse", "--verify", "HEAD").stdout.strip()
        if head == target:
            return
        ancestor = self._git("merge-base", "--is-ancestor", head, target)
        if ancestor.returncode != 0:
            raise LifecycleError("Repository cannot fast-forward to the prepared revision")
        result = self._git("merge", "--ff-only", "--no-edit", target, timeout=120)
        if result.returncode != 0:
            raise LifecycleError(
                "Fast-forward update failed: "
                + (result.stderr.strip() or result.stdout.strip()))

    def install(self, *, viewer_only: bool = False,
                ssh_host: str | None = None, ssh_user: str | None = None,
                ssh_identity: str | None = None,
                controller_tunnel: bool = False,
                enable_tunnel: bool = False) -> dict:
        with self.operation_lock():
            return self._install_locked(
                viewer_only=viewer_only, ssh_host=ssh_host,
                ssh_user=ssh_user, ssh_identity=ssh_identity,
                controller_tunnel=controller_tunnel,
                enable_tunnel=enable_tunnel)

    def _install_locked(self, *, viewer_only: bool = False,
                        ssh_host: str | None = None,
                        ssh_user: str | None = None,
                        ssh_identity: str | None = None,
                        controller_tunnel: bool = False,
                        enable_tunnel: bool = False) -> dict:
        config_files = self.initialize_config_files(
            viewer_only=viewer_only, include_standard=True)
        self.ensure_venv()
        pyproject = self.root / "pyproject.toml"
        installed = self.install_dependencies(pyproject)
        self._check_runtime_ready()
        validation = None
        if self.config_path.is_file():
            validation = self.validate_configuration(require_ready=False)
        tunnels = []
        if viewer_only and ssh_host:
            tunnels = self.setup_viewer_tunnels(
                ssh_host, ssh_user=ssh_user, ssh_identity=ssh_identity,
                controller_tunnel=controller_tunnel,
                enable=enable_tunnel)
        return {
            "install": True,
            "viewer_only": bool(viewer_only),
            "dependencies_installed": installed,
            "python": str(self.python_bin),
            "config_files": config_files,
            "config_validation": validation,
            "tunnels": tunnels,
        }

    def update(self, *, branch: str | None = None, fetch: bool = True,
               install: bool = False, rollback: bool = False,
               viewer_only: bool = False) -> dict:
        with self.operation_lock():
            if install:
                return self._install_locked(viewer_only=viewer_only)
            self.initialize_config_files()
            options = self.service_options()
            selected_branch = branch or options.branch
            current_branch = self._git_branch()
            if selected_branch and selected_branch != current_branch:
                raise LifecycleError(
                    f"Selected branch {selected_branch!r} does not match checked-out "
                    f"branch {current_branch!r}")
            if options.branch and options.branch != current_branch:
                raise LifecycleError(
                    f"Configured service branch {options.branch!r} does not match "
                    f"checked-out branch {current_branch!r}")
            selected_branch = current_branch
            if rollback:
                return self._rollback_locked(options)
            self._git_clean()
            instance = self._inspect_running(options)
            was_running = bool(instance["running"])
            if was_running:
                state = self.assess_control_state(options, running_instance=instance)
                if state["live_errors"]:
                    raise LifecycleError(
                        "Cannot verify active physical control sessions before update: "
                        + "; ".join(state["live_errors"]))
                if state["active_sessions"] or state["unresolved_restorations"]:
                    raise LifecycleError(
                        "Update refused: active or unresolved physical control session "
                        "requires operator reconciliation/restoration first.")
            else:
                disk = self._disk_control_state(options)
                if disk["unresolved_restorations"]:
                    raise LifecycleError(
                        "Update refused: unresolved physical restoration is outstanding.")
            active_before = self._load_active()
            active_manifest = active_before.get("current")
            preflight_manifest = None
            if active_manifest:
                try:
                    self._validate_active_deployment(active_manifest)
                    self._validate_deployment_environment(active_manifest)
                    preflight_manifest = active_manifest
                except LifecycleError:
                    preflight_manifest = None
            self.preflight(options, manifest=preflight_manifest)
            older_previous = active_before.get("previous")
            installed_revision = (active_before.get("current") or {}).get("revision")
            target = self._target_revision(selected_branch, fetch)
            head = self._git("rev-parse", "--verify", "HEAD").stdout.strip()
            ancestor = self._git("merge-base", "--is-ancestor", head, target)
            if head != target and ancestor.returncode != 0:
                raise LifecycleError(
                    "Local branch has diverged from the upstream branch; a fast-forward "
                    "update is required. No reset or merge was performed.")
            current = active_before.get("current")
            if (current and current.get("revision") == target and
                    not current.get("dirty") and head == target and
                    self._deployment_dir(current)):
                return {
                    "updated": False, "up_to_date": True,
                    "installed_revision": installed_revision,
                    "available_revision": target,
                    "branch": selected_branch,
                    "running": was_running,
                }
            manifest = self.prepare_deployment_from_commit(target, selected_branch)
            try:
                self.validate_deployment(manifest)
                if was_running:
                    current_db_schema = self._live_database_schema(
                        options, instance, active_manifest)
                else:
                    current_db_schema = self._quiescent_database_schema(options)
                self._check_schema_compatibility(
                    manifest, current_db_schema, phase="update")
                environment_preparation = self.prepare_deployment_environment(manifest)
                if isinstance(environment_preparation, dict) and \
                        isinstance(environment_preparation.get("environment"), dict):
                    manifest["environment"] = dict(
                        environment_preparation["environment"])
                    _safe_json(
                        Path(manifest["deployment_dir"]) / "release.json", manifest)
                elif isinstance(environment_preparation, bool):
                    # Compatibility with legacy synthetic test installers.
                    dependencies_updated = bool(environment_preparation)
                    if dependencies_updated:
                        digest, requirements = _dependency_spec(
                            Path(manifest["deployment_dir"]) / "pyproject.toml")
                        try:
                            self._build_dependency_marker(
                                Path(manifest["deployment_dir"]) / "pyproject.toml",
                                self.python_bin, digest, requirements)
                        except LifecycleError:
                            pass
                else:
                    raise LifecycleError(
                        "Deployment dependency preparation returned an invalid result")
                if isinstance(environment_preparation, dict):
                    dependencies_updated = bool(environment_preparation.get("updated"))
                self._validate_deployment_environment(manifest)
            except BaseException:
                self._remove_unreferenced_deployment(manifest)
                raise
            # Re-check live session state immediately before stopping.
            try:
                if was_running:
                    latest_instance = self._inspect_running(options)
                    if latest_instance["running"]:
                        self._assert_safe_to_stop(options, latest_instance)
                        self._stop_locked(options, latest_instance)
            except BaseException:
                self._remove_unreferenced_deployment(manifest)
                raise
            previous = active_before.get("current")
            failure = None
            activated = False
            try:
                # Final schema validation only after the Viewer is verified
                # stopped and its SQLite ownership is quiescent.
                current_db_schema = self._quiescent_database_schema(options)
                self._check_schema_compatibility(
                    manifest, current_db_schema, phase="post-stop")
                self._activate_deployment(manifest)
                activated = True
                started = self._start_locked(options, use_active_deployment=True)
                if not was_running:
                    latest = self._inspect_running(options)
                    if latest["running"]:
                        self._stop_locked(options, latest)
            except Exception as exc:
                failure = (exc if isinstance(exc, LifecycleError)
                           else LifecycleError(f"{type(exc).__name__}: {exc}"))
                # Stop a partially started new deployment before recovery.
                with contextlib.suppress(Exception):
                    latest = self._inspect_running(options)
                    if latest["running"]:
                        self._stop_locked(options, latest)
            if failure is not None:
                if activated:
                    rolled_back = self._restore_previous_deployment(
                        previous, keep_current_as_previous=False,
                        fallback_previous=older_previous)
                elif previous:
                    # The active pointer was never changed; preserve the exact
                    # pre-update record and only verify the previous deployment
                    # remains database-compatible before restarting it.
                    rolled_back = self._rollback_schema_compatible(previous)
                else:
                    rolled_back = False
                rollback_note = ""
                if rolled_back and was_running:
                    try:
                        self._start_locked(options, use_active_deployment=True)
                        rollback_note = "previous deployment restarted and verified"
                    except LifecycleError as rollback_exc:
                        rollback_note = f"previous deployment restart failed: {rollback_exc}"
                elif rolled_back:
                    rollback_note = "previous deployment restored; application remains stopped"
                elif previous and not self._rollback_schema_compatible(previous):
                    rollback_note = ("previous deployment preserved but not activated: "
                                     "database schema is newer than rollback supports")
                else:
                    rollback_note = "no previous deployment available for rollback"
                    if previous is None and active_before.get("current") is None:
                        self.active_path.unlink(missing_ok=True)
                self._remove_unreferenced_deployment(manifest)
                raise LifecycleError(
                    f"Update activation failed: {failure}. Recovery: {rollback_note}") from failure
            self._fast_forward_repository(target)
            return {
                "updated": True, "up_to_date": False,
                "installed_revision": installed_revision,
                "available_revision": target,
                "activated_revision": (manifest or {}).get("revision"),
                "deployment_id": (manifest or {}).get("deployment_id"),
                "previous_deployment": (previous or {}).get("deployment_id"),
                "branch": selected_branch,
                "dependencies_updated": dependencies_updated,
                "was_running": was_running,
                "running": was_running,
                "started_for_verification": not was_running,
                "ready": started.get("ready") if isinstance(started, dict) else None,
                "pruning": started.get("pruning") if isinstance(started, dict) else None,
                "environment": manifest.get("environment"),
            }
        # unreachable

    def _rollback_locked(self, options: ServiceOptions) -> dict:
        self._git_clean()
        self.validate_configuration(options, require_ready=False)
        active_before = self._load_active()
        current_manifest = active_before.get("current")
        previous = active_before.get("previous")
        if not previous or not self._deployment_dir(previous):
            raise LifecycleError("No preserved previous deployment is available")
        self._validate_active_deployment(previous)
        self._validate_deployment_environment(previous)
        instance = self._inspect_running(options)
        was_running = bool(instance["running"])
        if was_running:
            current_schema = self._live_database_schema(
                options, instance, current_manifest)
            self._check_schema_compatibility(
                previous, current_schema, phase="rollback")
            self._assert_safe_to_stop(options, instance)
            self._stop_locked(options, instance)
        else:
            current_schema = self._quiescent_database_schema(options)
            self._check_schema_compatibility(
                previous, current_schema, phase="rollback")
        try:
            # Final validation only after the Viewer is verified stopped and
            # the database is quiescent.
            current_schema = self._quiescent_database_schema(options)
            self._check_schema_compatibility(
                previous, current_schema, phase="rollback")
            self._restore_previous_deployment(previous, pin_rollback=True)
            started = self._start_locked(options, use_active_deployment=True)
            if not was_running:
                latest = self._inspect_running(options)
                if latest["running"]:
                    self._stop_locked(options, latest)
        except Exception as exc:
            with contextlib.suppress(Exception):
                latest = self._inspect_running(options)
                if latest["running"]:
                    self._stop_locked(options, latest)
            # Preserve the exact pre-rollback active pointer.
            if self._load_active() != active_before:
                with contextlib.suppress(OSError):
                    _safe_json(self.active_path, active_before)
            recovery_note = "current deployment remains active but stopped"
            if was_running and current_manifest:
                try:
                    self._start_locked(options, use_active_deployment=True)
                    recovery_note = "current deployment restarted and verified"
                except LifecycleError as recovery_exc:
                    recovery_note = (
                        f"current deployment restart failed: {recovery_exc}")
            raise LifecycleError(
                f"Rollback activation failed: {exc}. Recovery: {recovery_note}"
            ) from exc
        return {"rolled_back": True, "deployment_id": previous.get("deployment_id"),
                "revision": previous.get("revision"),
                "running": was_running, "ready": started.get("ready"),
                "pruning": started.get("pruning") if isinstance(started, dict) else None}

    # --------------------------------------------------------------- run entry
    def run(self) -> None:
        self.initialize_config_files()
        options = self.service_options()
        active = self._load_active()
        manifest = active.get("current")
        self._validate_active_deployment(manifest)
        launcher = self._ensure_launcher()
        if not self.python_bin.is_file():
            raise LifecycleError("Runtime interpreter is missing: " + str(self.python_bin))
        env = self._launcher_env()
        command = [str(self.python_bin), str(launcher["path"]),
                   "--root", str(self.root), "--config", str(self.config_path),
                   "--host", options.host, "--port", str(options.port)]
        if options.ems_config:
            command.extend(["--ems-config", options.ems_config])
        try:
            os.chdir(self.state_dir)
        except OSError:
            pass
        os.execve(str(self.python_bin), command, env)


def _parser():
    import argparse
    parser = argparse.ArgumentParser(prog="ari-sofar-lifecycle")
    parser.add_argument("--root", default=str(Path.cwd()))
    parser.add_argument("--config")
    parser.add_argument("--state-dir")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("restart")
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--json", action="store_true")
    update_parser = sub.add_parser("update")
    update_parser.add_argument("--branch")
    update_parser.add_argument("--no-fetch", action="store_true")
    update_parser.add_argument("--install", action="store_true")
    update_parser.add_argument("--viewer-only", action="store_true")
    update_parser.add_argument("--rollback", action="store_true")
    install_parser = sub.add_parser("install")
    install_parser.add_argument("--viewer-only", action="store_true")
    install_parser.add_argument("--ssh-host")
    install_parser.add_argument("--ssh-user")
    install_parser.add_argument("--ssh-identity")
    install_parser.add_argument("--controller-tunnel", action="store_true")
    install_parser.add_argument("--enable-tunnel", action="store_true")
    token_parser = sub.add_parser("provision-token")
    token_parser.add_argument("--output", required=True)
    token_source = token_parser.add_mutually_exclusive_group()
    token_source.add_argument("--from-file")
    token_source.add_argument("--stdin", action="store_true")
    token_parser.add_argument("--replace", action="store_true")
    tunnel_parser = sub.add_parser("setup-tunnel")
    tunnel_parser.add_argument("--unit", default="ari-sofar-snapshot-tunnel.service")
    tunnel_parser.add_argument("--ssh-host", required=True)
    tunnel_parser.add_argument("--ssh-user")
    tunnel_parser.add_argument("--ssh-identity")
    tunnel_parser.add_argument("--local-port", type=int, default=18082)
    tunnel_parser.add_argument("--remote-port", type=int, default=18082)
    tunnel_parser.add_argument("--enable", action="store_true")
    audit_parser = sub.add_parser("audit-permissions")
    audit_parser.add_argument("--path", action="append", default=[])
    remediation_parser = sub.add_parser("remediate-permissions")
    remediation_parser.add_argument("--path", action="append", default=[])
    remediation_parser.add_argument("--confirm", action="store_true")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--config")
    return parser


def _print_result(command: str, result: dict) -> None:
    if command == "start":
        if result.get("already_running"):
            print(f"SOFAR Monitor is already running (PID {result.get('pid')}): "
                  f"{result.get('url')}")
        else:
            print(f"SOFAR Monitor started (PID {result.get('pid')}): {result.get('url')}")
            manifest = result.get("deployment") or {}
            if manifest.get("revision"):
                print(f"  Running deployment {manifest.get('deployment_id')} · "
                      f"commit {manifest.get('revision')} · v{manifest.get('version')}")
    elif command == "stop":
        if result.get("was_running"):
            print(f"SOFAR Monitor stopped gracefully (PID {result.get('pid')}); "
                  "local acquisition ownership released.")
        else:
            print("SOFAR Monitor is not running.")
    elif command == "restart":
        print(f"SOFAR Monitor restarted (PID {result.get('pid')}): {result.get('url')}")
    elif command == "install":
        mode = "Viewer-only installation" if result.get("viewer_only") else "Installation"
        print(f"{mode} complete; dependencies "
              + ("installed." if result.get("dependencies_installed")
                 else "already current."))
        for item in result.get("config_files") or []:
            if item.get("created"):
                print(f"  Initialized {item.get('path')} from {item.get('example')}")
            elif item.get("status") == "existing":
                print(f"  Preserved existing {item.get('path')}")
        for tunnel in result.get("tunnels") or []:
            state = "created" if tunnel.get("created") else (
                "updated" if tunnel.get("changed") else "unchanged")
            print(f"  Tunnel {tunnel.get('unit')}: {state} ({tunnel.get('path')})")
        if result.get("viewer_only"):
            print("  Next: edit config.toml if needed, provision the owner-only "
                  "snapshot token, then run ./start-sofar-monitor.sh.")
    elif command == "provision-token":
        print(f"Token file {result.get('status')}: {result.get('path')} (owner-only; "
              "value not displayed)")
    elif command == "setup-tunnel":
        state = "created" if result.get("created") else (
            "updated" if result.get("changed") else "unchanged")
        print(f"Tunnel unit {result.get('unit')}: {state} ({result.get('path')})")
    elif command == "update":
        if result.get("install"):
            print("Dependencies " + ("installed." if result.get("dependencies_installed")
                                    else "already current."))
            for item in result.get("config_files") or []:
                if item.get("created"):
                    print(f"  Initialized {item.get('path')} from {item.get('example')}")
                elif item.get("status") == "existing":
                    print(f"  Preserved existing {item.get('path')}")
        elif result.get("up_to_date"):
            print(f"Already up to date at {result.get('available_revision')} "
                  f"({result.get('branch')}).")
        elif result.get("rolled_back"):
            print(f"Rolled back to {result.get('revision')} "
                  f"({result.get('deployment_id')}); running={result.get('running')}")
        else:
            print(f"Updated {result.get('installed_revision') or 'unmanaged'} -> "
                  f"{result.get('activated_revision')} ({result.get('branch')}).")
            print(f"  Deployment: {result.get('deployment_id')}")
            print(f"  Previous preserved: {result.get('previous_deployment') or '—'}")
            print("  Dependencies: " + ("updated" if result.get("dependencies_updated")
                                        else "unchanged"))
            if result.get("was_running"):
                print("  Application was running and is running the verified update.")
            else:
                print("  Application was stopped before update; verified and left stopped.")


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    lifecycle = Lifecycle(args.root, config_path=args.config,
                          state_dir=args.state_dir)
    try:
        command = args.command
        if command == "start":
            result = lifecycle.start()
            _print_result(command, result)
        elif command == "stop":
            result = lifecycle.stop()
            _print_result(command, result)
        elif command == "restart":
            result = lifecycle.restart()
            _print_result(command, result)
        elif command == "status":
            payload = lifecycle.status()
            if args.json:
                print(json.dumps(payload, indent=2, sort_keys=True))
            else:
                print(lifecycle.print_status(payload))
        elif command == "update":
            if args.viewer_only and not args.install:
                raise LifecycleError("--viewer-only is only valid with --install")
            result = lifecycle.update(
                branch=args.branch, fetch=not args.no_fetch,
                install=args.install, rollback=args.rollback,
                viewer_only=args.viewer_only)
            _print_result(command, result)
        elif command == "install":
            result = lifecycle.install(
                viewer_only=args.viewer_only, ssh_host=args.ssh_host,
                ssh_user=args.ssh_user, ssh_identity=args.ssh_identity,
                controller_tunnel=args.controller_tunnel,
                enable_tunnel=args.enable_tunnel)
            _print_result(command, result)
        elif command == "provision-token":
            token_text = None
            if args.stdin:
                token_text = sys.stdin.read()
            elif args.from_file:
                token_text = Path(args.from_file).expanduser().read_text(
                    encoding="utf-8")
            result = lifecycle.provision_token(
                args.output, token_text=token_text, replace=args.replace)
            _print_result(command, result)
        elif command == "setup-tunnel":
            result = lifecycle.ensure_tunnel_unit(
                args.unit, ssh_host=args.ssh_host, ssh_user=args.ssh_user,
                ssh_identity=args.ssh_identity, local_port=args.local_port,
                remote_port=args.remote_port, enable=args.enable)
            _print_result(command, result)
        elif command == "audit-permissions":
            result = lifecycle.audit_permissions(args.path or None)
            print(json.dumps(result, indent=2, sort_keys=True))
        elif command == "remediate-permissions":
            result = lifecycle.remediate_permissions(
                args.path or None, confirm=args.confirm)
            print(json.dumps(result, indent=2, sort_keys=True))
        elif command == "run":
            if args.config:
                lifecycle.config_path = Path(args.config).expanduser().resolve()
            lifecycle.run()
        return 0
    except LifecycleError as exc:
        print(f"ari-sofar lifecycle: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
