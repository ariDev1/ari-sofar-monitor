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
from .storage_support import ReadOnlySqliteUnavailable, open_sqlite_readonly

SERVICE_NAME = "ari-sofar-monitor.service"
TUNNEL_UNIT_DEFAULT = "ari-sofar-tunnel.service"
MANAGED_MARKER = "# Managed by ari-sofar-monitor lifecycle"
DEPLOYMENT_CONTRACT = "ari_sofar_deployment_v1"
ACTIVE_CONTRACT = "ari_sofar_active_deployment_v1"
RUNTIME_PATHS = ("pyproject.toml", "src/ari_sofar", "registers")
DEFAULT_EXTRAS = ("solarman", "rtu", "gateway")
SYSTEMD_STOP_TIMEOUT_S = 30.0
STOP_TIMEOUT_MARGIN_S = 10.0
SECRET_KEY_HINTS = ("token", "secret", "password", "credential", "authorization",
                    "cookie", "api_key", "private_key")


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


def _dependency_spec(pyproject_path: Path) -> tuple[str, list[str]]:
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LifecycleError(f"Cannot read {pyproject_path}: {exc}") from exc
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
    payload = {
        "requires_python": project.get("requires-python"),
        "dependencies": requirements,
        "extras": list(DEFAULT_EXTRAS),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return digest, requirements


def _dict_preview(value) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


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
        return {"contract": ACTIVE_CONTRACT, "current": current,
                "previous": previous, "updated_at": data.get("updated_at")}

    def _deployment_dir(self, deployment: dict | None) -> Path | None:
        if not deployment:
            return None
        raw = deployment.get("deployment_dir")
        if not raw:
            return None
        path = Path(raw)
        return path if path.is_dir() else None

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
        _safe_json(self.active_path, payload)

    def _restore_previous_deployment(self, previous: dict | None, *,
                                     keep_current_as_previous: bool = True,
                                     fallback_previous: dict | None = None) -> bool:
        if not previous or not self._deployment_dir(previous):
            return False
        if not self._rollback_schema_compatible(previous):
            return False
        active = self._load_active()
        if keep_current_as_previous:
            new_previous = active.get("current")
        else:
            new_previous = fallback_previous
        _safe_json(self.active_path, {
            "contract": ACTIVE_CONTRACT,
            "current": previous,
            "previous": new_previous,
            "updated_at": _utc_now(),
        })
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
                    "--ssh-identity to use the SSH agent/config.")
            identity_path = identity_path.resolve()
        target = f"{user}@{host}" if user else host
        ssh_command = ["/usr/bin/ssh", "-N"]
        if identity_path is not None:
            ssh_command.extend(["-i", str(identity_path)])
        ssh_command.extend([
            "-L", f"127.0.0.1:{local_port}:{remote_address}:{remote_port}",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "TCPKeepAlive=yes",
            "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=2",
            "-o", "ConnectTimeout=10",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            target,
        ])
        executable = " ".join(shlex.quote(item) for item in ssh_command)
        lines = [
            MANAGED_MARKER + " (SSH tunnel)",
            "[Unit]",
            f"Description=ARI SOFAR authenticated SSH tunnel ({unit_name})",
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "Type=simple",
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
                self._systemctl("daemon-reload", timeout=10)
        if enable and self.systemd_available():
            self._systemctl("enable", unit_name, timeout=10)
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
                               require_ready: bool = True) -> dict:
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
                load_ems_controller_view_config)
            view_config = load_ems_controller_view_config(self.config_path)
        except (OSError, ValueError) as exc:
            raise LifecycleError(
                f"Invalid [ems_controller] configuration in {self.config_path}: "
                f"{exc}") from exc
        if require_ready:
            from ari_sofar.gateway.security import (TokenFileError,
                                                    load_owner_only_token)
            if view_config.enabled:
                for label, token_file in (
                        ("status_token_file", view_config.status_token_file),
                        ("config_token_file", view_config.config_token_file)):
                    if not token_file:
                        continue
                    try:
                        load_owner_only_token(token_file)
                    except TokenFileError as exc:
                        raise LifecycleError(
                            f"Invalid [ems_controller].{label}: {exc}. Provision "
                            "an owner-only token file with .venv/bin/python -m "
                            "ari_sofar.lifecycle provision-token --output "
                            f"{token_file}, or copy the controller token over an "
                            "authenticated SSH channel without printing it.") from exc
            for device, interface in configured:
                if interface.transport == "shared_snapshot" and \
                        device.id != "inverter_home":
                    raise LifecycleError(
                        f"shared_snapshot is ARI-only; device {device.id!r} "
                        "cannot use it (Labor uses its existing path).")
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
            self._check_runtime_ready(settings)
        return {
            "configuration": str(self.config_path),
            "devices": [device.id for device, _interface in configured],
            "ems_config": options.ems_config,
            "ems_controller_enabled": bool(view_config.enabled),
            "validated": True,
        }

    def preflight(self, options: ServiceOptions | None = None) -> dict:
        """Validate dependencies/configuration and fail with actionable text."""
        return self.validate_configuration(options, require_ready=True)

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
        data = self._raw_config()
        service = data.get("service", {})
        if service is None:
            service = {}
        if not isinstance(service, dict):
            raise LifecycleError("[service] must be a TOML table")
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
            port = int(merged.get("port") or 8788)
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

    def _pid_alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            fields = stat.rsplit(")", 1)[1].split()
            return fields and fields[0] != "Z"
        except OSError:
            return False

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

    def _render_unit(self, options: ServiceOptions) -> str:
        tunnel_path = self._unit_path().parent / options.tunnel_unit
        tunnel_lines = []
        if tunnel_path.exists() and options.tunnel_unit != SERVICE_NAME:
            tunnel_lines = [f"After={options.tunnel_unit}",
                            f"Wants={options.tunnel_unit}"]
        lines = [
            MANAGED_MARKER,
            "[Unit]",
            "Description=ARI SOFAR Monitor workstation viewer and acquisition service",
            *tunnel_lines,
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "Type=simple",
            f"WorkingDirectory={self.root}",
            f"Environment=PYTHONPATH={self.root / 'src'}",
            f"ExecStart={self.python_bin} -m ari_sofar.lifecycle --root {self.root} "
            f"run --config {self.config_path}",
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
            self._systemctl("daemon-reload", timeout=10)
        if options.auto_start_explicit:
            if options.auto_start:
                self._systemctl("enable", SERVICE_NAME, timeout=10)
            else:
                self._systemctl("disable", SERVICE_NAME, timeout=10)
        elif new_unit:
            # Manual viewer startup is the default for new installations.
            self._systemctl("disable", SERVICE_NAME, timeout=10)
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
            "schema_version": schema,
            "created_at": _utc_now(),
            "source_root": str(source_root),
            "deployment_dir": str(deployment_dir),
            "runtime_paths": list(RUNTIME_PATHS),
        }

    def _git(self, *args, timeout=30.0):
        return _run_command(["git", "-C", str(self.root), *args],
                            env=self._base_env(), timeout=timeout)

    def _git_revision_info(self) -> tuple[str | None, str | None, bool]:
        revision = self._git("rev-parse", "--verify", "HEAD").stdout.strip() or None
        branch = self._git("symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip() or None
        status = self._git("status", "--porcelain", "--",
                           *RUNTIME_PATHS).stdout.strip()
        return revision, branch, bool(status)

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
        revision, branch, dirty = self._git_revision_info()
        fingerprint = self._fingerprint(self.root)
        if (current and current.get("source_fingerprint") == fingerprint and
                self._deployment_dir(current) and
                current.get("revision") == revision and
                bool(current.get("dirty")) == dirty):
            return current
        staging = self._new_deployment_dir()
        try:
            self._copy_working_tree(staging)
            manifest = self._finalize_staging(
                staging, {"revision": revision, "branch": branch, "dirty": dirty})
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise
        self._activate_deployment(manifest)
        return manifest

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
            result = _run_command(
                ["git", "-C", str(self.root), "archive", "--format=tar",
                 "--output", str(archive), revision, *RUNTIME_PATHS],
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
        if not (directory / "pyproject.toml").is_file():
            raise LifecycleError("Prepared deployment is missing pyproject.toml")
        if not (directory / "src/ari_sofar/__init__.py").is_file():
            raise LifecycleError("Prepared deployment is missing the ari_sofar package")
        frontend = directory / "src/ari_sofar/web/frontend/index.html"
        if not frontend.is_file():
            raise LifecycleError("Prepared deployment is missing frontend assets")
        interpreter = self.python_bin if self.python_bin.is_file() else Path(sys.executable)
        result = _run_command(
            [str(interpreter), "-m", "compileall", "-q", str(directory / "src")],
            env=self._base_env(), timeout=60)
        if result.returncode != 0:
            raise LifecycleError(
                "Prepared deployment failed Python validation: "
                + (result.stderr.strip() or result.stdout.strip()))
        current_db_schema = self._current_database_schema()
        target_schema = manifest.get("schema_version")
        if (isinstance(target_schema, int) and current_db_schema is not None and
                current_db_schema > target_schema):
            raise LifecycleError(
                f"Prepared deployment supports database schema v{target_schema}, "
                f"but the configured database is v{current_db_schema}; downgrade refused")

    def _current_database_schema(self) -> int | None:
        try:
            database = self._config_database_path()
        except LifecycleError:
            return None
        if not database.is_file():
            return None
        try:
            connection = open_sqlite_readonly(
                database, timeout=5, busy_timeout_ms=5000)
            try:
                row = connection.execute(
                    "SELECT version FROM schema_info LIMIT 1").fetchone()
                return int(row[0]) if row and row[0] is not None else None
            finally:
                connection.close()
        except ReadOnlySqliteUnavailable as exc:
            # Fail closed for deployment/schema guards when an existing
            # configured database cannot be safely inspected read-only because
            # its WAL/SHM sidecars are incomplete.
            raise LifecycleError(
                "Configured database cannot be inspected read-only: "
                f"{exc.reason}") from exc
        except (sqlite3.Error, OSError, ValueError):
            # Existing behavior preserves non-database/placeholder files as
            # "no readable schema"; sidecar-unavailable explicitly fails shut.
            return None

    def _rollback_schema_compatible(self, deployment: dict) -> bool:
        target_schema = deployment.get("schema_version")
        current = self._current_database_schema()
        if current is None or not isinstance(target_schema, int):
            return True
        return current <= target_schema

    # ---------------------------------------------------------- dependencies
    def _dependencies_marker(self) -> Path:
        return self.state_dir / "dependencies.json"

    def dependencies_current(self, pyproject_path: Path) -> bool:
        digest, _requirements = _dependency_spec(pyproject_path)
        marker = _read_json(self._dependencies_marker(), {})
        if isinstance(marker, dict) and marker.get("spec_hash") == digest:
            return True
        legacy = self.root / ".venv" / ".sofar-pyproject"
        if legacy.is_file():
            try:
                legacy_digest, _ = _dependency_spec(legacy)
                if legacy_digest == digest and self.python_bin.is_file():
                    _safe_json(self._dependencies_marker(), {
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
                              env=self.env, timeout=180)
        if result.returncode != 0 or not self.python_bin.is_file():
            raise LifecycleError(
                "Cannot create .venv: " + (result.stderr.strip() or result.stdout.strip()))

    def install_dependencies(self, pyproject_path: Path) -> bool:
        if self.dependencies_current(pyproject_path):
            return False
        self.ensure_venv()
        digest, requirements = _dependency_spec(pyproject_path)
        result = _run_command(
            [str(self.python_bin), "-m", "pip", "install", *requirements],
            cwd=self.root, env=self._base_env(), timeout=900)
        if result.returncode != 0:
            raise LifecycleError(
                "Dependency installation failed: "
                + (result.stderr.strip() or result.stdout.strip())[-1000:])
        _safe_json(self._dependencies_marker(), {
            "spec_hash": digest,
            "recorded_at": _utc_now(),
            "requirements": requirements,
        })
        return True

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

    def _check_runtime_ready(self, settings=None) -> None:
        if not self.python_bin.is_file():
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
            [str(self.python_bin), "-c", script, *modules],
            env=self._base_env(), timeout=20)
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
        disk = self._disk_control_state(options)
        live = {"active_sessions": [], "unresolved_restorations": [], "errors": []}
        instance = running_instance if running_instance is not None else self._inspect_running(options)
        if instance.get("running"):
            live = self._live_control_state(options)
        active = list(live["active_sessions"])
        seen = {item.get("session_id") for item in active}
        for item in disk["active_sessions"]:
            if item.get("session_id") not in seen:
                active.append(item)
        unresolved = list(live["unresolved_restorations"])
        keys = {(item.get("audit_session_id"), item.get("session_id"),
                 item.get("device_id")) for item in unresolved}
        for item in disk["unresolved_restorations"]:
            key = (item.get("audit_session_id"), item.get("session_id"),
                   item.get("device_id"))
            if key not in keys:
                keys.add(key)
                unresolved.append(item)
        return {
            "active_sessions": active,
            "unresolved_restorations": unresolved,
            "stale_sessions": disk["stale_sessions"],
            "live_errors": live["errors"],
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

    def _verify_acquisition(self, options: ServiceOptions) -> None:
        payload = self.http_json(options, "/api/v1/devices", timeout=3.0)
        devices = payload.get("devices")
        if not isinstance(devices, list):
            raise LifecycleError("Viewer device API returned an unexpected payload")
        workers = set(payload.get("workers") or [])
        settings, _error = self._load_settings_safe()
        expected = []
        if settings is not None:
            try:
                from ari_sofar.devices import device_has_active_interface
                expected = [device.id for device in settings.devices
                            if device.enabled and device_has_active_interface(device)
                            and device.address and device.address != "SET_LOCALLY"]
            except Exception:  # noqa: BLE001
                expected = []
        configured = {item.get("id") for item in devices}
        for device_id in expected:
            if device_id not in workers:
                raise LifecycleError(
                    f"Acquisition worker for {device_id} did not start")
            try:
                acquisition = self.http_json(
                    options,
                    f"/api/v1/devices/{device_id}/acquisition", timeout=2.0)
            except LifecycleError as exc:
                raise LifecycleError(
                    f"Acquisition status for {device_id} is unavailable: {exc}") from exc
            if not isinstance(acquisition, dict) or \
                    acquisition.get("actual") is None:
                raise LifecycleError(
                    f"Acquisition worker for {device_id} did not report a state")
        if expected and not configured.intersection(expected):
            raise LifecycleError("Configured acquisition devices are not exposed by the viewer")

    def _launch_standalone(self, manifest: dict, options: ServiceOptions):
        logs = self.state_dir / "logs"
        logs.mkdir(mode=0o700, parents=True, exist_ok=True)
        log_path = logs / "standalone.log"
        log = open(log_path, "ab", buffering=0)
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
        command = [
            str(self.python_bin), "-m", "ari_sofar.lifecycle",
            "--root", str(self.root), "--config", str(self.config_path),
            "run",
        ]
        env = self._base_env()
        env["ARI_SOFAR_STATE_DIR"] = str(self.state_dir)
        process = subprocess.Popen(
            command, cwd=str(self.root), env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True, close_fds=True)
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
            manifest = self.ensure_deployment_from_working_tree()
            active = self._load_active()
            if active.get("current", {}).get("deployment_id") != manifest.get("deployment_id"):
                raise LifecycleError("Failed to activate prepared local deployment")
        else:
            active = self._load_active()
            manifest = active.get("current")
            if not manifest or not self._deployment_dir(manifest):
                raise LifecycleError("No active deployment snapshot is available")
        self._check_control_unresolved_only(options)
        current_db_schema = self._current_database_schema()
        target_schema = manifest.get("schema_version")
        if (isinstance(target_schema, int) and current_db_schema is not None and
                current_db_schema > target_schema):
            raise LifecycleError(
                f"Cannot start deployment supporting schema v{target_schema}: "
                f"configured database is schema v{current_db_schema}")
        self.preflight(options)
        if self.systemd_available():
            self.ensure_systemd_unit(options)
            result = self._systemctl("start", SERVICE_NAME, timeout=30)
            if result.returncode != 0:
                raise LifecycleError(
                    "systemctl start failed: "
                    + (result.stderr.strip() or result.stdout.strip()))
            try:
                ready = self._wait_ready(options, manifest.get("deployment_id"))
                self._verify_acquisition(options)
            except LifecycleError:
                self._systemctl("stop", SERVICE_NAME, timeout=30)
                raise
            pid = self._inspect_running(options).get("pid")
            return {"started": True, "already_running": False,
                    "managed_by": "systemd", "pid": pid, "url": options.url,
                    "deployment": manifest, "ready": ready}
        process, log_path = self._launch_standalone(manifest, options)
        try:
            ready = self._wait_ready(options, manifest.get("deployment_id"))
            self._verify_acquisition(options)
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
        return {"started": True, "already_running": False,
                "managed_by": "standalone", "pid": process.pid,
                "url": options.url, "deployment": manifest, "ready": ready}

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
            instance = self._inspect_running(options)
            if instance["running"]:
                self._assert_safe_to_stop(options, instance)
                self._stop_locked(options, instance)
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
            "gateway_and_tunnel": {"tunnel": tunnel, "gateways": gateways},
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
            self.preflight(options)
            active_before = self._load_active()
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
            self.validate_deployment(manifest)
            dependencies_updated = self.install_dependencies(
                Path(manifest["deployment_dir"]) / "pyproject.toml")
            # Re-check live session state immediately before stopping.
            if was_running:
                latest_instance = self._inspect_running(options)
                if latest_instance["running"]:
                    self._assert_safe_to_stop(options, latest_instance)
                    self._stop_locked(options, latest_instance)
            previous = active_before.get("current")
            self._activate_deployment(manifest)
            failure = None
            try:
                started = self._start_locked(options, use_active_deployment=True)
                if not was_running:
                    latest = self._inspect_running(options)
                    if latest["running"]:
                        self._stop_locked(options, latest)
            except LifecycleError as exc:
                failure = exc
                # Stop a partially started new deployment before recovery.
                with contextlib.suppress(Exception):
                    latest = self._inspect_running(options)
                    if latest["running"]:
                        self._stop_locked(options, latest)
            if failure is not None:
                rolled_back = self._restore_previous_deployment(
                    previous, keep_current_as_previous=False,
                    fallback_previous=older_previous)
                rollback_started = False
                rollback_note = ""
                if rolled_back and was_running:
                    try:
                        self._start_locked(options, use_active_deployment=True)
                        rollback_started = True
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
            }
        # unreachable

    def _rollback_locked(self, options: ServiceOptions) -> dict:
        self._git_clean()
        active = self._load_active()
        previous = active.get("previous")
        if not previous or not self._deployment_dir(previous):
            raise LifecycleError("No preserved previous deployment is available")
        if not self._rollback_schema_compatible(previous):
            raise LifecycleError(
                "Previous deployment is preserved but rollback is incompatible with "
                "the current database schema")
        instance = self._inspect_running(options)
        was_running = bool(instance["running"])
        if was_running:
            self._assert_safe_to_stop(options, instance)
            self._stop_locked(options, instance)
        self._restore_previous_deployment(previous)
        try:
            started = self._start_locked(options, use_active_deployment=True)
            if not was_running:
                latest = self._inspect_running(options)
                if latest["running"]:
                    self._stop_locked(options, latest)
        except LifecycleError as exc:
            with contextlib.suppress(Exception):
                latest = self._inspect_running(options)
                if latest["running"]:
                    self._stop_locked(options, latest)
            # Put the failed current deployment back as active for diagnosis.
            active_now = self._load_active()
            if active_now.get("previous"):
                _safe_json(self.active_path, {
                    "contract": ACTIVE_CONTRACT,
                    "current": active_now.get("previous"),
                    "previous": previous,
                    "updated_at": _utc_now(),
                })
            raise LifecycleError(f"Rollback activation failed: {exc}") from exc
        return {"rolled_back": True, "deployment_id": previous.get("deployment_id"),
                "revision": previous.get("revision"),
                "running": was_running, "ready": started.get("ready")}

    # --------------------------------------------------------------- run entry
    def run(self) -> None:
        self.initialize_config_files()
        options = self.service_options()
        active = self._load_active()
        manifest = active.get("current")
        if not manifest or not self._deployment_dir(manifest):
            raise LifecycleError(
                "No active deployment snapshot. Run ./start-sofar-monitor.sh first.")
        directory = Path(manifest["deployment_dir"])
        if not self.python_bin.is_file():
            raise LifecycleError("Runtime interpreter is missing: " + str(self.python_bin))
        env = dict(self.env)
        env["PYTHONPATH"] = str(directory / "src") + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["ARI_SOFAR_DEPLOYMENT_MANIFEST"] = str(directory / "release.json")
        env["ARI_SOFAR_DEPLOYMENT_ROOT"] = str(directory)
        env["ARI_SOFAR_STATE_DIR"] = str(self.state_dir)
        command = [
            str(self.python_bin), "-m", "ari_sofar.cli", "--config",
            str(self.config_path), "serve",
            "--host", options.host, "--port", str(options.port),
        ]
        if options.ems_config:
            command.extend(["--ems-config", options.ems_config])
        os.chdir(self.root)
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
