"""Focused synthetic tests for dedicated autonomous gateway credentials.

The gateway is exercised only on loopback with the synthetic serial fixture;
no real serial port, inverter, production config or service is touched.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ari_sofar.gateway.config import GatewayConfigurationError, load_gateway_config
from ari_sofar.gateway.protocol import (
    COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
    COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
    COMMAND_OWNERSHIP_REVOKE_ENDPOINT,
    PROTOCOL_VERSION, READBACK_ENDPOINT, WRITE_ENDPOINT,
)
from ari_sofar.gateway.server import create_gateway_app
from test_gateway_command_ownership import (
    _acquire, _fc16_requests, _identity, _lease_ref, _readback_body,
    _running_command_gateway, _write_body,
)
from test_unbalanced_support_physical import (
    CommandSerial, _gateway_config_files, _http,
)

SCHEDULE_RULE = {
    "register_address": 0x1187, "width": 6, "function_code": 16,
    "gdes_min_w": -500, "gdes_max_w": 400,
    "blo_min_w": -200, "blo_max_w": 400,
    "bup_min_w": 0, "bup_max_w": 400,
    "require_blo_le_bup": True,
}
ALL_MANUAL_RULES = [
    {"register_address": 0x1038, "allowed_values": [0, 1]},
    {"register_address": 0x1104, "allowed_values": [0, 1]},
    {"register_address": 0x1110, "allowed_values": [0, 3, 4]},
    SCHEDULE_RULE,
    {"register_address": 0x1105, "width": 5, "field_bounds": {
        "power_control_flags": [0, 7],
        "active_export_limit_raw": [0, 1000],
        "active_import_limit_raw": [0, 1000],
        "reactive_power_setpoint_raw": [-1000, 1000],
        "power_factor_setpoint_raw": [-100, 100]}},
    {"register_address": 0x1023, "width": 2, "field_bounds": {
        "feed_in_limitation_mode": [0, 1],
        "feed_in_power_limit_w": [0, 500]}},
    {"register_address": 0x1130, "width": 4, "field_bounds": {
        "peak_shaving_threshold_1_w": [100, 65535],
        "peak_shaving_threshold_2_w": [100, 65535]}},
    {"register_address": 0x1187, "width": 10, "function_code": 16,
     "gdes_min_w": -500, "gdes_max_w": 400,
     "blo_min_w": -200, "blo_max_w": 400,
     "bup_min_w": 0, "bup_max_w": 400,
     "allowed_feed_in_min_w": -500, "allowed_feed_in_max_w": 500,
     "allowed_grid_import_min_w": -500, "allowed_grid_import_max_w": 500,
     "require_blo_le_bup": True},
]


def _config_with_autonomous(tmp_path, *, rules, autonomous_target=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    config_path, read_token, command_token, serial_path = \
        _gateway_config_files(tmp_path, rules=rules)
    auto_token = tmp_path / "autonomous.token"
    auto_token.write_text("autonomous-token\n")
    auto_token.chmod(0o600)
    if autonomous_target == "read":
        autonomous_path = read_token
    elif autonomous_target == "manual":
        autonomous_path = command_token
    else:
        autonomous_path = auto_token
    text = config_path.read_text().replace(
        "[command]\n",
        f'[command]\nautonomous_token_file = "{autonomous_path}"\n', 1)
    config_path.write_text(text)
    return config_path, read_token, command_token, auto_token


def test_autonomous_credential_config_is_narrow_and_distinct(tmp_path):
    config_path, read_token, command_token, auto_token = \
        _config_with_autonomous(tmp_path, rules=ALL_MANUAL_RULES)
    config = load_gateway_config(config_path)
    assert config.command is not None
    assert Path(config.command.autonomous_token_file) == auto_token
    assert config.command.autonomous_rule_for(0x1110, 1).allowed_values == (
        0, 3, 4)
    schedule = config.command.autonomous_rule_for(0x1187, 6)
    assert schedule is not None
    assert schedule.schedule_bounds_dict == {
        "gdes_w": (-500, 400), "blo_w": (-200, 400),
        "bup_w": (0, 400)}
    feed_in = config.command.autonomous_rule_for(0x1023, 2)
    assert feed_in is not None
    assert feed_in.kind == "feed_in_limit"
    assert feed_in.function_code == 16
    assert feed_in.feed_in_bounds_dict == {
        "feed_in_limitation_mode": (0, 1),
        "feed_in_power_limit_w": (0, 500)}
    remote = config.command.autonomous_rule_for(0x1105, 5)
    assert remote is not None
    assert remote.kind == "remote_power_block"
    assert remote.function_code == 16
    assert remote.remote_bounds_dict == {
        "power_control_flags": (0, 7),
        "active_export_limit_raw": (0, 1000),
        "active_import_limit_raw": (0, 1000),
        "reactive_power_setpoint_raw": (-1000, 1000),
        "power_factor_setpoint_raw": (-100, 100)}
    peak = config.command.autonomous_rule_for(0x1130, 4)
    assert peak is not None
    assert peak.kind == "peak_shaving_thresholds"
    assert peak.function_code == 16
    assert peak.peak_shaving_bounds_dict == {
        "peak_shaving_threshold_1_w": (100, 65535),
        "peak_shaving_threshold_2_w": (100, 65535)}
    for address, width in ((0x1038, 1), (0x1104, 1),
                           (0x1187, 10), (0x1110, 2)):
        assert config.command.autonomous_rule_for(address, width) is None
    assert [rule.range_key for rule in config.command.autonomous_rules()] == [
        (0x1110, 1), (0x1187, 6), (0x1023, 2), (0x1105, 5),
        (0x1130, 4)]
    # Manual credential rules remain unchanged (including mode 4 and all families).
    assert config.command.rule_for(0x1110, 1).allowed_values == (0, 3, 4)
    for address, width in ((0x1038, 1), (0x1104, 1), (0x1105, 5),
                           (0x1023, 2), (0x1130, 4), (0x1187, 10)):
        assert config.command.rule_for(address, width) is not None

    # Autonomous token path must be distinct from read and manual command tokens.
    bad, _, _, _ = _config_with_autonomous(
        tmp_path / "same-read", rules=ALL_MANUAL_RULES,
        autonomous_target="read")
    with pytest.raises(GatewayConfigurationError, match="distinct from the read"):
        load_gateway_config(bad)
    bad, _, _, _ = _config_with_autonomous(
        tmp_path / "same-manual", rules=ALL_MANUAL_RULES,
        autonomous_target="manual")
    with pytest.raises(GatewayConfigurationError, match="distinct from command.token_file"):
        load_gateway_config(bad)
    # Existing approved rules must contain both autonomous scopes.
    bad, _, _, _ = _config_with_autonomous(
        tmp_path / "missing-schedule",
        rules=[{"register_address": 0x1110, "allowed_values": [0, 3, 4]}])
    with pytest.raises(GatewayConfigurationError, match="0x1187/6"):
        load_gateway_config(bad)
    bad, _, _, _ = _config_with_autonomous(
        tmp_path / "missing-mode", rules=[SCHEDULE_RULE])
    with pytest.raises(GatewayConfigurationError, match="0x1110/1"):
        load_gateway_config(bad)

    # Token files are owner-only and token values must be distinct at app creation.
    auto_token.chmod(0o644)
    with pytest.raises(GatewayConfigurationError, match="permissions"):
        create_gateway_app(config, token="read-token",
                           command_token="write-token",
                           serial_factories={"inverter_1": lambda **_: CommandSerial()})
    auto_token.chmod(0o600)
    with pytest.raises(GatewayConfigurationError, match="distinct from the manual"):
        create_gateway_app(config, token="read-token",
                           command_token="write-token",
                           autonomous_command_token="write-token",
                           serial_factories={"inverter_1": lambda **_: CommandSerial()})
    with pytest.raises(GatewayConfigurationError, match="distinct from the read"):
        create_gateway_app(config, token="read-token",
                           command_token="write-token",
                           autonomous_command_token="read-token",
                           serial_factories={"inverter_1": lambda **_: CommandSerial()})
    # Supplying an autonomous token without the config field is refused.
    (tmp_path / "plain").mkdir()
    plain_path, plain_read, plain_command, _ = _gateway_config_files(
        tmp_path / "plain", rules=ALL_MANUAL_RULES)
    plain = load_gateway_config(plain_path)
    with pytest.raises(GatewayConfigurationError, match="requires command.autonomous_token_file"):
        create_gateway_app(plain, token="read-token",
                           command_token="write-token",
                           autonomous_command_token="autonomous-token",
                           serial_factories={"inverter_1": lambda **_: CommandSerial()})


def test_autonomous_credential_scope_rejections_and_ownership_binding(tmp_path):
    serial = CommandSerial(mode_value=0, register_value=1)
    serial.registers[0x1104] = 1
    for address, value in zip(range(0x1105, 0x110A),
                              [0, 1000, 1000, 0, 100]):
        serial.registers[address] = value
    for address, value in zip(range(0x1023, 0x1025), [0, 0]):
        serial.registers[address] = value
    for address, value in zip(range(0x1130, 0x1134), [0, 300, 0, 400]):
        serial.registers[address] = value
    with _running_command_gateway(
            tmp_path, serial=serial, rules=ALL_MANUAL_RULES,
            command_token="write-token",
            autonomous_token="autonomous-token") as gateway:
        port = gateway["port"]
        manual_token = "write-token"
        auto_token = "autonomous-token"

        # Auth remains separate and credentials bind to their ownership mode.
        status, envelope = _acquire(port, mode="manual_control",
                                    token="read-token")
        assert status == 401 and envelope["error_category"] == "authentication_error"
        status, envelope = _acquire(
            port, mode="manual_control", owner_id="auto-wrong-mode",
            token=auto_token)
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"
        status, envelope = _acquire(
            port, mode="autonomous_control", owner_id="manual-wrong-mode",
            token=manual_token)
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"

        # Autonomous credential acquires autonomous ownership and can only use
        # the narrowed 0x1110, 0x1187/6 and 0x1023/2 scopes.
        status, envelope = _acquire(
            port, mode="autonomous_control", owner_id="ems-auto",
            token=auto_token)
        assert status == 200 and envelope["request_status"] == "success"
        auto_lease = _lease_ref(envelope)
        assert auto_lease["mode"] == "autonomous_control"
        assert _fc16_requests(serial) == []

        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=manual_token,
            body=_readback_body(request_id="manual-using-auto-lease",
                                ownership=auto_lease))
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-rb-mode",
                                ownership=auto_lease))
        assert status == 200 and envelope["raw_words"] == [0]
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-rb-schedule",
                                register_address=0x1187, quantity=6,
                                ownership=auto_lease))
        assert status == 200 and envelope["raw_words"] == [0] * 6
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-rb-feed-in",
                                register_address=0x1023, quantity=2,
                                ownership=auto_lease))
        assert status == 200 and envelope["raw_words"] == [0, 0]
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-rb-remote-power",
                                register_address=0x1105, quantity=5,
                                ownership=auto_lease))
        assert status == 200 and envelope["raw_words"] == [
            0, 1000, 1000, 0, 100]
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-rb-peak",
                                register_address=0x1130, quantity=4,
                                ownership=auto_lease))
        assert status == 200 and envelope["raw_words"] == [
            0, 300, 0, 400]
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-rb-1038",
                                register_address=0x1038,
                                ownership=auto_lease))
        assert status == 403 and envelope["error_category"] == "register_not_allowed"
        assert _fc16_requests(serial) == []

        # Autonomous mode 4 is allowed when the manual rule permits it.
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(request_id="auto-mode-4", nonce="auto-mode-4-n",
                             words=[4], ownership=auto_lease))
        assert status == 200 and envelope["readback_raw_words"] == [4]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(request_id="auto-mode-5", nonce="auto-mode-5-n",
                             words=[5], ownership=auto_lease))
        assert status == 403 and envelope["error_category"] == "value_not_allowed"

        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(request_id="auto-mode-3", nonce="auto-mode-3-n",
                             words=[3], ownership=auto_lease))
        assert status == 200 and envelope["readback_raw_words"] == [3]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(request_id="auto-mode-0", nonce="auto-mode-0-n",
                             words=[0], ownership=auto_lease))
        assert status == 200 and envelope["readback_raw_words"] == [0]
        schedule_words = [0, 0, 0, 100, 0, 400]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(
                request_id="auto-schedule", nonce="auto-schedule-n",
                register_address=0x1187, quantity=6, words=schedule_words,
                ownership=auto_lease))
        assert status == 200
        assert envelope["readback_raw_words"] == schedule_words
        # Schedule bounds and Blo<=Bup remain enforced for autonomous token.
        for request_id, words in (
                ("auto-sched-oob", [0, 0, 0, 100, 0, 401]),
                ("auto-sched-order", [0, 0, 0, 400, 0, 100])):
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token=auto_token,
                body=_write_body(
                    request_id=request_id, nonce=request_id + "-n",
                    register_address=0x1187, quantity=6, words=words,
                    ownership=auto_lease))
            assert status == 403
            assert envelope["error_category"] == "value_not_allowed"
        feed_in_words = [1, 1]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(
                request_id="auto-feed-in", nonce="auto-feed-in-n",
                register_address=0x1023, quantity=2, words=feed_in_words,
                ownership=auto_lease))
        assert status == 200
        assert envelope["readback_raw_words"] == feed_in_words
        for request_id, words in (
                ("auto-feed-oob-mode", [2, 0]),
                ("auto-feed-oob-power", [1, 6])):
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token=auto_token,
                body=_write_body(
                    request_id=request_id, nonce=request_id + "-n",
                    register_address=0x1023, quantity=2, words=words,
                    ownership=auto_lease))
            assert status == 403
            assert envelope["error_category"] == "value_not_allowed"
        remote_words = [6, 1000, 1000, 0, 98]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(
                request_id="auto-remote-power", nonce="auto-remote-power-n",
                register_address=0x1105, quantity=5, words=remote_words,
                ownership=auto_lease))
        assert status == 200
        assert envelope["readback_raw_words"] == remote_words
        for request_id, words in (
                ("auto-remote-flags-oob", [8, 1000, 1000, 0, 100]),
                ("auto-remote-export-oob", [1, 1001, 1000, 0, 100]),
                ("auto-remote-pf-oob", [6, 1000, 1000, 0, 101])):
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token=auto_token,
                body=_write_body(
                    request_id=request_id, nonce=request_id + "-n",
                    register_address=0x1105, quantity=5, words=words,
                    ownership=auto_lease))
            assert status == 403
            assert envelope["error_category"] == "value_not_allowed"
        peak_words = [0, 350, 0, 450]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=auto_token,
            body=_write_body(
                request_id="auto-peak", nonce="auto-peak-n",
                register_address=0x1130, quantity=4, words=peak_words,
                ownership=auto_lease))
        assert status == 200
        assert envelope["readback_raw_words"] == peak_words
        for request_id, words in (
                ("auto-peak-t1-oob", [0, 99, 0, 100]),
                ("auto-peak-t2-oob", [0, 100, 1, 0])):
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token=auto_token,
                body=_write_body(
                    request_id=request_id, nonce=request_id + "-n",
                    register_address=0x1130, quantity=4, words=words,
                    ownership=auto_lease))
            assert status == 403
            assert envelope["error_category"] == "value_not_allowed"
        writes_before = len(_fc16_requests(serial))

        # All other manual command families are rejected at gateway level.
        other_families = (
            ("auto-1038", 0x1038, 1, [0]),
            ("auto-1104", 0x1104, 1, [0]),
            ("auto-1187-10", 0x1187, 10,
             [0, 0, 0, 100, 0, 100, 0, 100, 0, 200]),
        )
        for request_id, address, quantity, words in other_families:
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token=auto_token,
                body=_write_body(
                    request_id=request_id, nonce=request_id + "-n",
                    register_address=address, quantity=quantity, words=words,
                    ownership=auto_lease))
            assert status == 403, (request_id, envelope)
            assert envelope["error_category"] == "register_not_allowed", (
                request_id, envelope)
            status, envelope = _http(
                port, "POST", READBACK_ENDPOINT, token=auto_token,
                body=_readback_body(
                    request_id=request_id + "-rb", register_address=address,
                    quantity=quantity, ownership=auto_lease))
            assert status == 403, (request_id + "-rb", envelope)
            assert envelope["error_category"] == "register_not_allowed"
        assert len(_fc16_requests(serial)) == writes_before

        # Manual credential cannot release/revoke autonomous ownership; auto
        # credential owns release/revoke for autonomous mode only.
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT, token=manual_token,
            body={**_identity(), "request_id": "manual-rel-auto",
                  "lease_id": auto_lease["lease_id"],
                  "owner_id": "ems-auto", "mode": "autonomous_control"})
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_REVOKE_ENDPOINT, token=manual_token,
            body={**_identity(), "request_id": "manual-rev-auto",
                  "lease_id": auto_lease["lease_id"]})
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT, token=auto_token,
            body={**_identity(), "request_id": "auto-rel",
                  "lease_id": auto_lease["lease_id"],
                  "owner_id": "ems-auto", "mode": "autonomous_control"})
        assert status == 200 and envelope["ownership"]["released"] is True

        # Manual credential and existing full rule functionality remain intact.
        status, envelope = _acquire(port, mode="manual_control",
                                    owner_id="manual-user", token=manual_token)
        assert status == 200
        manual_lease = _lease_ref(envelope)
        status, envelope = _acquire(port, mode="autonomous_control",
                                    owner_id="ems-auto-2", token=auto_token)
        assert status == 409
        assert envelope["error_category"] == "command_ownership_conflict"
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token=auto_token,
            body=_readback_body(request_id="auto-using-manual-lease",
                                ownership=manual_lease))
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=manual_token,
            body=_write_body(request_id="manual-1038", nonce="manual-1038-n",
                             register_address=0x1038, words=[0],
                             ownership=manual_lease))
        assert status == 200 and envelope["readback_raw_words"] == [0]
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token=manual_token,
            body=_write_body(request_id="manual-mode-4",
                             nonce="manual-mode-4-n",
                             words=[4], ownership=manual_lease))
        assert status == 200 and envelope["readback_raw_words"] == [4]
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT, token=auto_token,
            body={**_identity(), "request_id": "auto-rel-manual",
                  "lease_id": manual_lease["lease_id"],
                  "owner_id": "manual-user", "mode": "manual_control"})
        assert status == 403
        assert envelope["error_category"] == "command_credential_scope_mismatch"
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT, token=manual_token,
            body={**_identity(), "request_id": "manual-rel",
                  "lease_id": manual_lease["lease_id"],
                  "owner_id": "manual-user", "mode": "manual_control"})
        assert status == 200 and envelope["ownership"]["released"] is True

        # Gateway status advertises the narrower autonomous credential rules.
        status, envelope = _http(port, "GET", "/v1/status",
                                 token="read-token")
        assert status == 200
        autonomous = (envelope.get("command") or {}).get("autonomous") or {}
        assert autonomous.get("configured") is True
        assert autonomous.get("mode") == "autonomous_control"
        auto_rules = autonomous.get("rules") or []
        assert [(rule["register_address"], rule["width"],
                 rule["allowed_values"]) for rule in auto_rules] == [
            (0x1110, 1, [0, 3, 4]), (0x1187, 6, []), (0x1023, 2, []),
            (0x1105, 5, []), (0x1130, 4, [])]
        manual_mode_rule = next(
            rule for rule in envelope["command"]["rules"]
            if rule["register_address"] == 0x1110 and rule["width"] == 1)
        assert manual_mode_rule["allowed_values"] == [0, 3, 4]
