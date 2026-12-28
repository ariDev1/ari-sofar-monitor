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
