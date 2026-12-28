"""Focused synthetic tests for the inverter profile switch helper."""
from __future__ import annotations

import pytest

from ari_sofar.inverter_switch import (
    SwitchError, device_snapshot_port, load_manifest, plan_switch,
    relocate_device_config, update_device_enabled_flags,
)


SAMPLE = '''database = "ari-sofar.sqlite"

[[devices]]
id = "inverter_home"
enabled = true
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "local_snapshot"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18082
token_file = "/tmp/ari.token"

# Alternative lab inverter...
[[devices]]
id = "inverter_lab"
enabled = false
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "local_snapshot"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18083
token_file = "/tmp/labor.token"

[[devices]]
id = "inverter_lab_2"
enabled = true
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "local_snapshot"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18083
token_file = "/tmp/labor.token"
'''


def test_plan_switch_groups_only_devices_on_same_snapshot_port(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(SAMPLE, encoding="utf-8")
    plan = plan_switch(SAMPLE, config, snapshot_port=18083,
                       target_id="inverter_lab")
    assert plan.site_ids == ("inverter_lab", "inverter_lab_2")
    assert plan.token_file == "/tmp/labor.token"
    with pytest.raises(SwitchError, match="No Viewer devices are configured"):
        plan_switch(SAMPLE, config, snapshot_port=18086,
                    target_id="inverter_lab_2")


def test_plan_switch_requires_target_snapshot_interface_active(tmp_path):
    config = tmp_path / "config.toml"
    text = SAMPLE.replace(
        'id = "inverter_lab_2"\nenabled = true\nactive_interface = "local_snapshot"',
        'id = "inverter_lab_2"\nenabled = true\nactive_interface = "remote_rs485"')
    config.write_text(text, encoding="utf-8")
    with pytest.raises(SwitchError, match="must select its shared_snapshot"):
        plan_switch(text, config, snapshot_port=18083,
                    target_id="inverter_lab_2")


def test_update_device_enabled_flags_preserves_comments_and_other_sites():
    updated = update_device_enabled_flags(
        SAMPLE, site_ids={"inverter_lab", "inverter_lab_2"},
        target_id="inverter_lab")
    assert "# Alternative lab inverter..." in updated
    assert 'id = "inverter_home"\nenabled = true' in updated
    assert 'id = "inverter_lab"\nenabled = true' in updated
    assert 'id = "inverter_lab_2"\nenabled = false' in updated
    # Interface-level enabled flags remain untouched.
    assert updated.count('transport = "shared_snapshot"\nenabled = true') == 3


RELOCATE_SAMPLE = '''[[devices]]
id = "inverter_home"
enabled = true
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "remote_rs485"
name = "Remote RS485 via ARI gateway"
transport = "remote_rtu"
enabled = true
address = "127.0.0.1"
port = 18080
gateway_channel = "inverter_1"
slave_id = 1
use_tls = false
token_file = "/tmp/ari-gw.token"
network_timeout_s = 4.0

[[devices.interfaces]]
id = "local_snapshot"
name = "ARI snapshot"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18082
token_file = "/tmp/ari.token"
use_tls = false
network_timeout_s = 4.0

[[devices]]
id = "inverter_lab"
enabled = false
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "local_snapshot"
name = "Labor snapshot"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18083
token_file = "/tmp/labor.token"
use_tls = false
network_timeout_s = 4.0

[[devices]]
id = "inverter_lab_2"
enabled = true
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "remote_rs485"
name = "Remote RS485 via Labor gateway"
transport = "remote_rtu"
enabled = true
address = "127.0.0.1"
port = 18081
gateway_channel = "inverter_1"
slave_id = 1
use_tls = false
token_file = "/tmp/labor-gw.token"
network_timeout_s = 4.0

[[devices.interfaces]]
id = "local_snapshot"
name = "Labor snapshot"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18083
token_file = "/tmp/labor.token"
use_tls = false
network_timeout_s = 4.0
'''


def test_relocate_device_updates_site_endpoints_and_preserves_identity(tmp_path):
    import tomllib
    config = tmp_path / "config.toml"
    config.write_text(RELOCATE_SAMPLE, encoding="utf-8")
    assert device_snapshot_port(RELOCATE_SAMPLE, "inverter_lab_2") == 18083
    moved = relocate_device_config(
        RELOCATE_SAMPLE, device_id="inverter_lab_2", snapshot_port=18082)
    data = tomllib.loads(moved)
    rows = {row["id"]: row for row in data["devices"]}
    target = rows["inverter_lab_2"]
    assert target["active_interface"] == "local_snapshot"
    interfaces = {item["transport"]: item for item in target["interfaces"]}
    assert interfaces["shared_snapshot"]["port"] == 18082
    assert interfaces["shared_snapshot"]["token_file"] == "/tmp/ari.token"
    assert interfaces["remote_rtu"]["port"] == 18080
    assert interfaces["remote_rtu"]["token_file"] == "/tmp/ari-gw.token"
    # Other profiles are untouched.
    assert rows["inverter_lab"]["interfaces"][0]["port"] == 18083
    assert rows["inverter_home"]["interfaces"][1]["port"] == 18082
    assert device_snapshot_port(moved, "inverter_lab_2") == 18082
    plan = plan_switch(moved, config, snapshot_port=18082,
                       target_id="inverter_lab_2")
    assert plan.site_ids == ("inverter_home", "inverter_lab_2")
    with pytest.raises(SwitchError, match="No existing device profile"):
        relocate_device_config(
            RELOCATE_SAMPLE, device_id="inverter_lab_2", snapshot_port=18099)


def test_load_manifest_rejects_missing_fields(tmp_path):
    path = tmp_path / "switch.json"
    path.write_text('{"sites": {"lab": {"snapshot_port": 18083}}}',
                    encoding="utf-8")
    with pytest.raises(SwitchError, match="Invalid site 'lab'"):
        load_manifest(path)


def test_plan_and_relocate_reject_unsafe_device_ids_and_stale_remote_endpoints(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(SAMPLE, encoding="utf-8")
    with pytest.raises(SwitchError, match="target device id"):
        plan_switch(SAMPLE, config, snapshot_port=18083,
                    target_id="../inverter_lab")
    with pytest.raises(SwitchError, match="device id"):
        relocate_device_config(
            RELOCATE_SAMPLE, device_id="../inverter_lab_2",
            snapshot_port=18082)
    no_remote = RELOCATE_SAMPLE.replace(
        '''[[devices.interfaces]]
id = "remote_rs485"
name = "Remote RS485 via ARI gateway"
transport = "remote_rtu"
enabled = true
address = "127.0.0.1"
port = 18080
gateway_channel = "inverter_1"
slave_id = 1
use_tls = false
token_file = "/tmp/ari-gw.token"
network_timeout_s = 4.0

''', "")
    with pytest.raises(SwitchError, match="stale source-site gateway"):
        relocate_device_config(
            no_remote, device_id="inverter_lab_2", snapshot_port=18082)


def test_failed_move_restores_source_owner_restarts_viewer_and_config(
        tmp_path, monkeypatch):
    import json
    import types
    import ari_sofar.inverter_switch as switch_module

    root = tmp_path / "root"
    root.mkdir()
    config = root / "config.toml"
    config.write_text(RELOCATE_SAMPLE, encoding="utf-8")
    manifest = tmp_path / "switch.json"
    manifest.write_text(json.dumps({"sites": {
        "home": {"snapshot_port": 18082, "ssh_key": "~/.ssh/key",
                 "ssh_target": "home", "owner_service": "owner@home",
                 "owner_config": "~/home.toml",
                 "owner_profiles": "~/profiles",
                 "owner_python": "/usr/bin/python3"},
        "lab": {"snapshot_port": 18083, "ssh_key": "~/.ssh/key",
                "ssh_target": "lab", "owner_service": "owner@lab",
                "owner_config": "~/lab.toml",
                "owner_profiles": "~/profiles",
                "owner_python": "/usr/bin/python3"},
    }}))
    calls = []
    monkeypatch.setattr(switch_module, "_viewer_running", lambda _root: True)
    monkeypatch.setattr(
        switch_module, "_fetch_remote_profile",
        lambda site, target: 'device_id = "inverter_lab_2"\n'
        'firmware = "V112351"\nprotocol_version = "01.08"\n')
    def root_script(root_path, name, args=None, timeout=120.0):
        calls.append(("root", name, tuple(args or ())))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(switch_module, "_run_root_script", root_script)
    def run_ssh(site, script, *, input_text=None, timeout=60.0):
        calls.append(("ssh", site.name, script))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(switch_module, "_run_ssh", run_ssh)
    monkeypatch.setattr(
        switch_module, "_apply_remote_profile",
        lambda site, target: (_ for _ in ()).throw(
            SwitchError("synthetic target apply failure")))
    monkeypatch.setattr(
        switch_module, "_start_remote_owner",
        lambda site: calls.append(("start_remote_owner", site.name)))
    with pytest.raises(SwitchError, match="synthetic target apply failure"):
        switch_module.switch_profile(
            root=root, config_path=config, manifest_path=manifest,
            site_name="home", target_id="inverter_lab_2", move=True)
    assert config.read_text(encoding="utf-8") == RELOCATE_SAMPLE
    assert ("start_remote_owner", "lab") in calls
    assert ("root", "start-sofar-monitor.sh", ()) in calls
    assert any(item[0] == "ssh" and "systemctl --user stop owner@lab" in item[2]
               for item in calls)


def test_remote_profile_activation_script_rolls_back_on_restart_failure(
        tmp_path, monkeypatch):
    import ari_sofar.inverter_switch as switch_module

    site = switch_module.SiteSpec(
        name="home", snapshot_port=18082, ssh_key="~/.ssh/key",
        ssh_target="home", owner_service="owner@home",
        owner_config="~/home.toml", owner_profiles="~/profiles",
        owner_python="/usr/bin/python3")
    captured = {}
    def run_ssh(site_arg, script, *, input_text=None, timeout=60.0):
        captured["script"] = script
        return switch_module.subprocess.CompletedProcess(
            ["ssh"], 1, stdout="", stderr="restart failed")
    monkeypatch.setattr(switch_module, "_run_ssh", run_ssh)
    with pytest.raises(SwitchError, match="restart failed"):
        switch_module._apply_remote_profile(site, "inverter_lab")
    script = captured["script"]
    assert "trap rollback_remote EXIT" in script
    assert "if ! systemctl --user restart" in script
    assert "cp -p \"$backup\" \"$cfg\"" in script
