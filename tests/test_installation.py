"""Focused synthetic installation/config-portability tests (no hardware/services)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import sys

import pytest

import ari_sofar
from ari_sofar import lifecycle as lifecycle_module
from ari_sofar.config_files import (ConfigInitializationError,
                                    initialize_config_file,
                                    provision_owner_only_token)
from ari_sofar.devices import load_settings
from ari_sofar.ems.config import load_ems_config
from ari_sofar.ems_controller import VERSION as CONTROLLER_VERSION
from ari_sofar.ems_controller.config import load_controller_config
from ari_sofar.gateway.config import load_gateway_config
from ari_sofar.lifecycle import Lifecycle, LifecycleError
from ari_sofar.local_acquisition import VERSION as LOCAL_VERSION
from ari_sofar.local_acquisition.config import load_local_acquisition_config
from ari_sofar.transport.factory import all_transport_ids
from ari_sofar.web.ems_controller import load_ems_controller_view_config

ROOT = Path(__file__).parents[1]
EXAMPLES = (
    "config.example.toml",
    "config.viewer.example.toml",
    "config.ems.example.toml",
    "config.gateway.example.toml",
    "config.local-acquisition.example.toml",
    "config.ems-controller.example.toml",
    "config.ems-controller.snapshot.example.toml",
)


def _copy_examples(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in EXAMPLES:
        shutil.copy2(ROOT / name, target / name)


class InstallLifecycle(Lifecycle):
    """Lifecycle with synthetic dependency installation (no network/venv)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("python_bin", sys.executable)
        kwargs.setdefault("sleep", lambda _seconds: None)
        super().__init__(*args, **kwargs)
        self.install_calls = []

    def ensure_venv(self):
        return None

    def install_dependencies(self, pyproject_path):
        self.install_calls.append(str(pyproject_path))
        return False


def _write_config(path: Path, *, ems_config: bool = False,
                  transport: str = "solarman_v5") -> None:
    ems_line = 'ems_config = "config.ems.toml"\n' if ems_config else ""
    if transport == "shared_snapshot":
        device = '''[[devices]]
id = "inverter_home"
name = "Viewer-only synthetic"
transport = "shared_snapshot"
address = "127.0.0.1"
port = 18082
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
token_file = "~/.config/ari-sofar-monitor/snapshot.token"
use_tls = false
network_timeout_s = 4.0
'''
    elif transport == "modbus_rtu":
        device = '''[[devices]]
id = "inverter_home"
name = "RTU synthetic"
transport = "modbus_rtu"
address = "/dev/serial/by-id/synthetic-rtu"
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
'''
    else:
        device = '''[[devices]]
id = "inverter_home"
name = "Synthetic installation"
transport = "solarman_v5"
address = "192.0.2.10"
port = 8899
logger_serial = 12345
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
'''
    database = str(path.parent / "ari-sofar.sqlite")
    path.write_text(
        f'database = "{database}"\n'
        'catalogue = "registers/sofar_hyd_g3.toml"\n'
        "retention_hours = 24\n\n"
        "[service]\n"
        'host = "127.0.0.1"\n'
        "port = 18788\n"
        "auto_start = false\n"
        f"{ems_line}\n{device}",
        encoding="utf-8")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_stable_release_version_and_ram_first_contract():
    assert ari_sofar.__version__ == "0.11.0"
    assert CONTROLLER_VERSION == ari_sofar.__version__
    assert LOCAL_VERSION == ari_sofar.__version__
    assert "shared_snapshot" in all_transport_ids()
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.startswith("# Changelog\n\n## 0.11.0")
    installation = (ROOT / "docs" / "installation.md").read_text(encoding="utf-8")
    assert "Viewer-only" in installation and "migration" in installation.lower()
    assert "provision-token" in installation and "SSH tunnel" in installation


def test_missing_configs_initialized_without_overwriting_existing(tmp_path):
    work = tmp_path / "work"
    _copy_examples(work)
    existing = work / "config.toml"
    existing.write_text("# operator-owned configuration\n", encoding="utf-8")
    existing.chmod(0o640)
    lifecycle = InstallLifecycle(work, state_dir=work / ".runtime",
                                 env={"HOME": str(tmp_path / "home")})
    results = lifecycle.initialize_config_files(include_standard=True)
    by_name = {Path(item["path"]).name: item for item in results}
    assert by_name["config.toml"]["status"] == "existing"
    assert existing.read_text(encoding="utf-8") == "# operator-owned configuration\n"
    assert _mode(existing) == 0o640  # existing file/permissions untouched
    for name in ("config.ems.toml", "config.gateway.toml",
                 "config.local-acquisition.toml",
                 "config.ems-controller.toml",
                 "config.ems-controller.snapshot.toml"):
        target = work / name
        assert target.is_file()
        assert _mode(target) == 0o600
        assert by_name[name]["created"] is True
    again = lifecycle.initialize_config_files(include_standard=True)
    assert all(not item.get("created") for item in again)
    assert all(item.get("status") in ("existing", "template_missing") for item in again)

    # A missing main config with --viewer-only is initialized from the
    # Viewer-only example, still without overwriting the existing EMS file.
    ems_before = (work / "config.ems.toml").read_bytes()
    existing.unlink()
    viewer = lifecycle.initialize_config_files(viewer_only=True)
    assert viewer[0]["created"] is True
    assert existing.read_text(encoding="utf-8") == (
        work / "config.viewer.example.toml").read_text(encoding="utf-8")
    assert _mode(existing) == 0o600
    assert (work / "config.ems.toml").read_bytes() == ems_before


def test_missing_ems_config_initialized_and_startup_preflight_succeeds(tmp_path,
                                                                       monkeypatch):
    work = tmp_path / "work"
    _copy_examples(work)
    _write_config(work / "config.toml", ems_config=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(work)
    lifecycle = InstallLifecycle(work, state_dir=work / ".runtime",
                                 env=dict(os.environ))
    assert not (work / "config.ems.toml").exists()
    results = lifecycle.initialize_config_files()
    assert (work / "config.ems.toml").is_file()
    assert _mode(work / "config.ems.toml") == 0o600
    assert any(Path(item["path"]).name == "config.ems.toml" and item["created"]
               for item in results)
    validation = lifecycle.preflight()
    assert validation["validated"] is True
    assert validation["ems_config"] == str((work / "config.ems.toml").resolve())
    assert validation["devices"] == ["inverter_home"]
    # Existing EMS config is never overwritten by a later startup/update.
    custom = b"[ems]\nenabled = false\n"
    (work / "config.ems.toml").write_bytes(custom)
    lifecycle.initialize_config_files()
    assert (work / "config.ems.toml").read_bytes() == custom


def test_preflight_actionable_errors_for_invalid_config_dependency_and_token(
        tmp_path, monkeypatch):
    work = tmp_path / "work"
    _copy_examples(work)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(work)
    env = {"HOME": str(tmp_path / "home"), "PATH": os.environ.get("PATH", "")}

    # Invalid TOML is reported with remediation and never overwritten.
    bad = work / "config.toml"
    bad.write_text("database = [\n", encoding="utf-8")
    before = bad.read_bytes()
    lifecycle = InstallLifecycle(work, state_dir=work / ".runtime", env=env)
    with pytest.raises(LifecycleError, match="Invalid configuration") as exc:
        lifecycle.validate_configuration()
    assert "never overwritten" in str(exc.value)
    assert bad.read_bytes() == before

    # Fresh example without a configured endpoint gets actionable guidance.
    (work / "config.toml").write_text(
        (work / "config.example.toml").read_text(encoding="utf-8"),
        encoding="utf-8")
    with pytest.raises(LifecycleError, match="No enabled device with a configured endpoint"):
        lifecycle.validate_configuration()

    # Missing dependency is named with install instructions before start.
    _write_config(work / "config.toml", transport="modbus_rtu")
    original_run = lifecycle_module._run_command

    def fake_missing_serial(command, **kwargs):
        class Result:
            returncode = 0
            stdout = json.dumps(["serial"]) + "\n"
            stderr = ""
        if "importlib.util" in " ".join(str(item) for item in command):
            return Result()
        return original_run(command, **kwargs)

    monkeypatch.setattr(lifecycle_module, "_run_command", fake_missing_serial)
    with pytest.raises(LifecycleError, match="Missing Python dependency") as exc:
        lifecycle.validate_configuration()
    assert "serial" in str(exc.value)
    assert "./install-sofar-monitor.sh" in str(exc.value)
    monkeypatch.setattr(lifecycle_module, "_run_command", original_run)

    # Missing owner-only snapshot token is actionable for Viewer-only setup.
    _write_config(work / "config.toml", transport="shared_snapshot")
    with pytest.raises(LifecycleError, match="Credential for device inverter_home") as exc:
        lifecycle.validate_configuration()
    assert "provision-token" in str(exc.value)
    assert "0600" in str(exc.value)


def test_portable_user_relative_paths_across_config_loaders(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    device_config = tmp_path / "config.toml"
    device_config.write_text(
        'database = "~/data/app.sqlite"\n'
        'catalogue = "${HOME}/registers/sofar_hyd_g3.toml"\n'
        "\n[[devices]]\n"
        'id = "inverter_home"\n'
        'name = "Portable"\n'
        'transport = "shared_snapshot"\n'
        'address = "127.0.0.1"\n'
        "port = 18082\n"
        "enabled = true\n"
        'catalogue = "sofar_hyd_g3"\n'
        'token_file = "~/.config/ari-sofar-monitor/snapshot.token"\n'
        "use_tls = false\n",
        encoding="utf-8")
    settings = load_settings(device_config)
    assert settings.database == str(home / "data" / "app.sqlite")
    assert settings.catalogue_path == str(home / "registers" / "sofar_hyd_g3.toml")
    assert settings.devices[0].token_file == str(
        home / ".config" / "ari-sofar-monitor" / "snapshot.token")

    ems_source = (ROOT / "config.ems.example.toml").read_text(encoding="utf-8")
    ems_path = tmp_path / "ems.toml"
    ems_path.write_text(
        ems_source.replace('database = "ari-sofar-ems.sqlite"',
                           'database = "$HOME/.local/state/ems.sqlite"'),
        encoding="utf-8")
    ems = load_ems_config(ems_path)
    assert ems.database == str(home / ".local" / "state" / "ems.sqlite")

    gateway_source = (ROOT / "config.gateway.example.toml").read_text(encoding="utf-8")
    gateway_path = tmp_path / "gateway.toml"
    gateway_path.write_text(
        gateway_source.replace(
            'token_file = "~/.config/ari-sofar-gateway/token"',
            'token_file = "$HOME/.config/ari-sofar-gateway/token"', 1),
        encoding="utf-8")
    gateway = load_gateway_config(gateway_path)
    assert gateway.server.token_file == str(
        home / ".config" / "ari-sofar-gateway" / "token")

    local_path = tmp_path / "local.toml"
    shutil.copy2(ROOT / "config.local-acquisition.example.toml", local_path)
    local = load_local_acquisition_config(local_path)
    assert local.state_dir == str(home / ".local" / "state" /
                                  "ari-sofar-local-acquisition")
    assert local.gateway.token_file == str(
        home / ".config" / "ari-sofar-gateway" / "token")
    assert local.api.token_file == str(
        home / ".config" / "ari-sofar-local-acquisition" / "api.token")
    assert local.resolved_api_token_file == local.api.token_file

    controller_path = tmp_path / "controller.toml"
    shutil.copy2(ROOT / "config.ems-controller.example.toml", controller_path)
    controller = load_controller_config(controller_path)
    assert controller.state_dir == str(home / ".local" / "state" /
                                       "ari-sofar-ems-controller")
    assert controller.gateway.token_file == str(
        home / ".config" / "ari-sofar-gateway" / "token")
    assert controller.api.token_file == str(
        home / ".config" / "ari-sofar-ems-controller" / "api.token")
    assert controller.api.configuration_token_file == str(
        home / ".config" / "ari-sofar-ems-controller" / "configuration.token")

    snapshot_path = tmp_path / "snapshot.toml"
    shutil.copy2(ROOT / "config.ems-controller.snapshot.example.toml", snapshot_path)
    snapshot = load_controller_config(snapshot_path)
    assert snapshot.snapshot is not None
    assert snapshot.snapshot.token_file == str(
        home / ".config" / "ari-sofar-ems-controller" / "snapshot.token")

    viewer_path = tmp_path / "main.toml"
    viewer_path.write_text(
        "[ems_controller]\n"
        "enabled = false\n"
        'status_token_file = "~/.config/ari-sofar-monitor/controller-api.token"\n'
        'config_token_file = "~/.config/ari-sofar-monitor/controller-config.token"\n',
        encoding="utf-8")
    viewer = load_ems_controller_view_config(viewer_path)
    assert viewer.status_token_file == str(
        home / ".config" / "ari-sofar-monitor" / "controller-api.token")
    assert viewer.config_token_file == str(
        home / ".config" / "ari-sofar-monitor" / "controller-config.token")


def test_provision_token_is_owner_only_no_overwrite_and_never_prints_value(tmp_path,
                                                                          monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    target = home / ".config" / "ari-sofar-monitor" / "snapshot.token"
    result = provision_owner_only_token(target)
    assert result["created"] is True and result["status"] == "created"
    secret = target.read_text(encoding="utf-8").strip()
    assert len(secret) >= 32
    assert secret not in json.dumps(result)
    assert _mode(target) == 0o600
    assert _mode(target.parent) == 0o700
    with pytest.raises(ConfigInitializationError, match="Refusing to overwrite"):
        provision_owner_only_token(target)
    assert target.read_text(encoding="utf-8").strip() == secret
    replaced = provision_owner_only_token(target, token_text="new-token\n",
                                          replace=True)
    assert replaced["status"] == "replaced"
    assert target.read_text(encoding="utf-8") == "new-token\n"
    assert _mode(target) == 0o600
    with pytest.raises(ConfigInitializationError, match="non-empty"):
        provision_owner_only_token(target, token_text="  \n", replace=True)


def test_viewer_only_install_tokens_and_tunnel_units_isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    work = tmp_path / "work"
    _copy_examples(work)
    monkeypatch.chdir(work)
    systemd_dir = tmp_path / "systemd-user"
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "ARI_SOFAR_SYSTEMD_DIR": str(systemd_dir),
        "ARI_SOFAR_DISABLE_SYSTEMD": "1",
    }
    lifecycle = InstallLifecycle(work, state_dir=work / ".runtime", env=env)
    result = lifecycle.install(viewer_only=True)
    assert result["viewer_only"] is True and result["install"] is True
    config_path = work / "config.toml"
    assert config_path.read_text(encoding="utf-8") == (
        work / "config.viewer.example.toml").read_text(encoding="utf-8")
    assert _mode(config_path) == 0o600
    assert (work / "config.ems.toml").is_file()

    # Viewer-only config is valid but preflight refuses before token provisioning.
    with pytest.raises(LifecycleError, match="Credential for device inverter_home"):
        lifecycle.preflight()

    # Provision the matching snapshot token (as if copied via SSH --stdin).
    token_path = home / ".config" / "ari-sofar-monitor" / "snapshot.token"
    lifecycle.provision_token(token_path, token_text="synthetic-viewer-token\n")
    assert _mode(token_path) == 0o600
    assert lifecycle.preflight()["validated"] is True

    # Existing config is preserved by a later install + tunnel setup.
    marker = config_path.read_text(encoding="utf-8") + "\n# preserved\n"
    config_path.write_text(marker, encoding="utf-8")
    identity = tmp_path / "id_ed25519_viewer"
    identity.write_text("synthetic-private-key-not-used", encoding="utf-8")
    identity.chmod(0o600)
    tunnel_result = lifecycle.install(
        viewer_only=True, ssh_host="omarchy.invalid", ssh_user="operator",
        ssh_identity=str(identity), controller_tunnel=True)
    assert config_path.read_text(encoding="utf-8") == marker
    units = {item["unit"]: item for item in tunnel_result["tunnels"]}
    assert set(units) == {"ari-sofar-snapshot-tunnel.service",
                          "ari-sofar-controller-tunnel.service"}
    snapshot_unit = Path(units["ari-sofar-snapshot-tunnel.service"]["path"])
    controller_unit = Path(units["ari-sofar-controller-tunnel.service"]["path"])
    assert snapshot_unit.is_file() and controller_unit.is_file()
    assert str(snapshot_unit).startswith(str(systemd_dir))
    snapshot_text = snapshot_unit.read_text(encoding="utf-8")
    assert "127.0.0.1:18082:127.0.0.1:18082" in snapshot_text
    assert "operator@omarchy.invalid" in snapshot_text
    assert "StrictHostKeyChecking=yes" in snapshot_text
    assert "BatchMode=yes" in snapshot_text
    assert str(identity) in snapshot_text
    assert "synthetic-viewer-token" not in snapshot_text
    assert "127.0.0.1:18090:127.0.0.1:18090" in controller_unit.read_text(
        encoding="utf-8")

    # Invalid/missing identity is refused with actionable text.
    with pytest.raises(LifecycleError, match="SSH identity file does not exist"):
        lifecycle.ensure_tunnel_unit(
            "ari-sofar-snapshot-tunnel.service", ssh_host="omarchy.invalid",
            ssh_identity=str(tmp_path / "missing-key"))


def test_web_config_initializer_preserves_files(tmp_path):
    source = tmp_path / "config.example.toml"
    source.write_text("database = 'synthetic.sqlite'\n", encoding="utf-8")
    target = tmp_path / "config.toml"
    first = initialize_config_file(target, search_dirs=(tmp_path,))
    assert first["created"] is True and _mode(target) == 0o600
    target.write_text("database = 'operator.sqlite'\n", encoding="utf-8")
    second = initialize_config_file(target, search_dirs=(tmp_path,))
    assert second["status"] == "existing"
    assert target.read_text(encoding="utf-8") == "database = 'operator.sqlite'\n"
    with pytest.raises(ConfigInitializationError, match="template"):
        initialize_config_file(tmp_path / "other" / "custom.toml",
                               default_example="missing.example.toml",
                               search_dirs=(tmp_path,))
