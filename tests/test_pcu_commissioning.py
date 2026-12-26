"""Focused synthetic tests for PCU 2 production commissioning integration.

No real serial port, gateway, inverter, controller, database or service is
accessed. All HTTP/gateway and controller fixtures are isolated synthetic
loopback objects in temporary directories.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import threading

import pytest
from aiohttp.test_utils import TestServer

from ari_sofar.gateway.config import (
    GatewayConfigurationError, load_gateway_config,
)
from ari_sofar.gateway.ownership import CommandOwnershipStore
from ari_sofar.gateway.protocol import (
    COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
    COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
    PROTOCOL_VERSION, READ_ENDPOINT, READBACK_ENDPOINT, WRITE_ENDPOINT,
)
from ari_sofar.gateway.server import create_gateway_app
from ari_sofar.local_acquisition.config import load_local_acquisition_config
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_commissioning import (
    PCU_COMMISSIONING_AUTHORIZATION_SCHEMA,
    PCU_SELECTOR_RESTORATION_JOURNAL_SCHEMA,
    EmsControllerHandoverClient, PcuCommissioningAuthorization,
    PcuCommissioningError, PcuLiveCommissioningCoordinator,
    PcuSelectorCommandClient, PcuSelectorCommandClientError,
    SelectorRestorationJournal,
    build_pcu_energy_balance, load_pcu_commissioning_authorization,
)
from ari_sofar.local_acquisition.pcu_investigation import (
    PCU_IDENTITY_ADDRESS, PcuInvestigationError,
)
from test_shared_acquisition import (
    BASE_WORDS, FakeClock, FakeReadTransport, _write_local_config,
)
from test_unbalanced_support_physical import (
    CommandSerial, CommandSerialFactory,
)
from test_pcu_telemetry import (
    PCU_MODULES, PcuFakeTransport, _ascii_words,
)

# Synthetic identity bytes matching the shape of the live Stage 1 baseline;
# real device serials stay in ignored private evidence only.
STAGE1_IDENTITY = [1] + _ascii_words("TEST-PCU-0001")


def _write_token(path: Path, value: str) -> str:
    path.write_text(value + "\n", encoding="utf-8")
    path.chmod(0o600)
    return str(path)


def _authorization_data(tmp_path: Path, **overrides):
    token = _write_token(tmp_path / "pcu_commissioning.token", "commission-token")
    now = datetime.now(timezone.utc)
    data = {
        "schema": PCU_COMMISSIONING_AUTHORIZATION_SCHEMA,
        "authorization_id": "ari-pcu2-stage2-test-20261226",
        "operator": "operator",
        "purpose": "ARI PCU 2 single supervised investigation",
        "device_id": "inverter_home",
        "firmware": "V120005",
        "protocol_version": "01.36",
        "gateway_channel": "inverter_1",
        "slave_id": 1,
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path":
            "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_TEST-if00-port0",
        "command_token_file": token,
        "issued_at": (now - timedelta(seconds=5)).isoformat(),
        "expires_at": (now + timedelta(seconds=600)).isoformat(),
        "original_selector": 1,
        "target_selector": 2,
        "allowed_values": [1, 2],
        "max_selector_writes": 2,
        "expected_population": 2,
        "expected_pcu1_identity_raw_words": list(STAGE1_IDENTITY),
        "explicit_write_authorization": True,
        "operator_on_site": True,
        "independent_shutdown_ready": True,
    }
    data.update(overrides)
    return data


def _write_authorization(tmp_path: Path, **overrides) -> Path:
    path = tmp_path / "pcu_commissioning_authorization.json"
    path.write_text(json.dumps(_authorization_data(tmp_path, **overrides),
                               indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def test_pcu_commissioning_authorization_is_dedicated_and_short_lived(tmp_path):
    path = _write_authorization(tmp_path)
    auth = load_pcu_commissioning_authorization(path)
    assert auth.authorization_id == "ari-pcu2-stage2-test-20261226"
    assert auth.allowed_values == (1, 2)
    assert auth.max_selector_writes == 2
    assert auth.expected_population == 2
    assert auth.expected_pcu1_identity_raw_words == STAGE1_IDENTITY
    assert auth.allows_live_write() is True
    assert auth.public_dict()["original_selector"] == 1
    assert auth.public_dict()["target_selector"] == 2
    # Expired and malformed authorizations fail closed.
    expired = _write_authorization(
        tmp_path,
        issued_at=(datetime.now(timezone.utc) - timedelta(seconds=3500)).isoformat(),
        expires_at=(datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat())
    with pytest.raises(PcuCommissioningError, match="expired"):
        load_pcu_commissioning_authorization(expired,
                                             now=datetime.now(timezone.utc))
    for overrides, message in (
            ({"allowed_values": [1, 2, 3]}, "allowed_values"),
            ({"max_selector_writes": 3}, "max_selector_writes"),
            ({"expected_population": 3}, "expected_population"),
            ({"device_id": "inverter_lab"}, "restricted to ARI"),
            ({"expected_pcu1_identity_raw_words": STAGE1_IDENTITY[:10]},
             "expected_pcu1_identity"),
            ({"independent_shutdown_ready": False}, "independent_shutdown_ready")):
        bad = _write_authorization(tmp_path, **overrides)
        with pytest.raises(PcuCommissioningError, match=message):
            load_pcu_commissioning_authorization(bad)
    # Permissions must be owner-only.
    path.chmod(0o644)
    with pytest.raises(PcuCommissioningError, match="owner-only"):
        load_pcu_commissioning_authorization(path)


def _selector_gateway_config(tmp_path: Path, *, rules=None,
                             commission_token=True, autonomous_token=True,
                             device_id="inverter_home", channel="inverter_1",
                             firmware="V120005", protocol_version="01.36",
                             slave_id=1):
    read = _write_token(tmp_path / "read.token", "read-token")
    manual = _write_token(tmp_path / "command.token", "write-token")
    commission = (_write_token(tmp_path / "pcu_commissioning.token",
                               "commission-token") if commission_token else None)
    autonomous = (_write_token(tmp_path / "autonomous.token",
                               "autonomous-token") if autonomous_token else None)
    serial_path = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_TEST-if00-port0"
    if rules is None:
        rules = [
            {"register_address": 0x1110, "width": 1, "function_code": 16,
             "allowed_values": [0, 3]},
            {"register_address": 0x1187, "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400, "require_blo_le_bup": True},
            {"register_address": 0x6044, "width": 1, "function_code": 16,
             "allowed_values": [1, 2]},
        ]
    pieces = []
    for rule in rules:
        lines = ["[[command.rules]]"]
        for key, value in rule.items():
            if isinstance(value, bool):
                rendered = "true" if value else "false"
            elif isinstance(value, (list, tuple)):
                rendered = "[" + ", ".join(str(v) for v in value) + "]"
            else:
                rendered = str(value)
            lines.append(f"{key} = {rendered}")
        pieces.append("\n".join(lines))
    command_lines = [
        "[command]",
        f'token_file = "{manual}"',
        f'channel = "{channel}"',
        f"slave_id = {slave_id}",
        f'device_id = "{device_id}"',
        f'firmware = "{firmware}"',
        f'protocol_version = "{protocol_version}"',
        f'expected_serial_path = "{serial_path}"',
    ]
    if commission is not None:
        command_lines.append(f'commissioning_token_file = "{commission}"')
    if autonomous is not None:
        command_lines.append(f'autonomous_token_file = "{autonomous}"')
    config = tmp_path / "gateway.toml"
    config.write_text("\n".join([
        "[server]",
        'bind_address = "127.0.0.1"',
        "port = 8080",
        f'protocol = "{PROTOCOL_VERSION}"',
        f'token_file = "{read}"',
        'allowed_clients = ["127.0.0.1/32", "::1/128"]',
        "request_timeout_s = 4.0",
        "",
        "[channels.inverter_1]",
        f'serial_path = "{serial_path}"',
        "slave_id = 1",
        "serial_timeout_s = 0.2",
        "serial_min_gap_ms = 20.0",
        "recovery_window_s = 0.1",
        "",
        "[[channels.inverter_1.allowlist]]",
        "slave_id = 1",
        "address = 0x0404",
        "quantity = 1",
        "",
        "\n".join(command_lines),
        "",
        "\n\n".join(pieces),
        "",
    ]) + "\n")
    return config, read, manual, commission, autonomous, serial_path


def test_gateway_selector_rule_is_exact_ari_only_and_never_autonomous(tmp_path):
    config_path, read, manual, commission, autonomous, serial = \
        _selector_gateway_config(tmp_path)
    config = load_gateway_config(config_path)
    selector = config.command.rule_for(0x6044, 1)
    assert selector is not None and selector.kind == "pcu_selector"
    assert selector.allowed_values == (1, 2)
    assert selector.function_code == 16 and selector.width == 1
    assert selector.credential_scope == "commissioning_control"
    assert config.command.rule_for_credential(0x6044, 1, "commissioning_control") \
        is selector
    assert config.command.rule_for_credential(0x6044, 1, "manual_control") is None
    assert config.command.rule_for_credential(0x6044, 1, "autonomous_control") is None
    assert config.command.autonomous_rule_for(0x6044, 1) is None
    assert all(rule.register_address != 0x6044
               for rule in config.command.autonomous_rules())
    assert config.command.commissioning_token_file is not None
    # Exact allowed values only.
    bad_dir = tmp_path / "bad_values"
    bad_dir.mkdir()
    for index, values in enumerate(([1], [2], [1, 2, 3])):
        case_dir = bad_dir / f"case-{index}"
        case_dir.mkdir()
        bad, *_ = _selector_gateway_config(
            case_dir, rules=[
                {"register_address": 0x6044, "width": 1,
                 "function_code": 16, "allowed_values": values}],
            autonomous_token=False)
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)
    # ARI inverter_1 identity only; commissioning token distinct.
    for overrides in (
            {"device_id": "inverter_lab"},
            {"channel": "inverter_2"},
            {"firmware": "V112351"},
            {"protocol_version": "01.08"},
            {"slave_id": 2}):
        d = tmp_path / ("id-" + "_".join(f"{k}-{v}" for k, v in overrides.items()))
        d.mkdir()
        bad, *_ = _selector_gateway_config(d, autonomous_token=False, **overrides)
        with pytest.raises(GatewayConfigurationError):
            load_gateway_config(bad)
    d = tmp_path / "missing_token"
    d.mkdir()
    bad, *_ = _selector_gateway_config(
        d, commission_token=False, autonomous_token=False)
    with pytest.raises(GatewayConfigurationError, match="commissioning_token_file"):
        load_gateway_config(bad)
    d = tmp_path / "same_token"
    d.mkdir()
    bad, _, manual, *_ = _selector_gateway_config(
        d, autonomous_token=False)
    text = bad.read_text().replace(
        f'commissioning_token_file = "{d / "pcu_commissioning.token"}"',
        f'commissioning_token_file = "{manual}"')
    bad.write_text(text)
    with pytest.raises(GatewayConfigurationError, match="distinct"):
        load_gateway_config(bad)


def _http(port, method, path, *, token, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        status = response.status
    finally:
        connection.close()
    return status, json.loads(raw.decode())


@contextmanager
def _running_selector_gateway(tmp_path, **config_kwargs):
    config_path, read, manual, commission, autonomous, serial_path = \
        _selector_gateway_config(tmp_path, **config_kwargs)
    config = load_gateway_config(config_path)
    serial = CommandSerial(register_value=1, mode_value=3)
    serial.registers[0x6044] = 1
    factory = CommandSerialFactory(serial)
    store = CommandOwnershipStore()
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        autonomous_command_token="autonomous-token",
        commissioning_command_token="commission-token",
        serial_factories={"inverter_1": factory}, ownership_store=store)
    loop = asyncio.new_event_loop()
    ready = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = TestServer(app)
            await runner.start_server()
            ready["port"] = runner.port
            ready["runner"] = runner

        loop.run_until_complete(start())
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    for _ in range(100):
        if "port" in ready:
            break
        import time
        time.sleep(0.02)
    try:
        yield {
            "port": ready["port"], "serial": serial, "store": store,
            "read": "read-token", "manual": "write-token",
            "autonomous": "autonomous-token", "commission": "commission-token",
            "token_files": (read, manual, commission, autonomous),
        }
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["runner"].close())
        loop.close()


def _identity(**overrides):
    return {
        "protocol": PROTOCOL_VERSION, "device_id": "inverter_home",
        "firmware": "V120005", "protocol_version": "01.36",
        "channel": "inverter_1", "slave_id": 1, **overrides,
    }


def _acquire_lease(port, *, mode, owner_id, token, ttl_s=30.0):
    return _http(
        port, "POST", COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, token=token,
        body={**_identity(), "request_id": f"acq-{mode}-{owner_id}",
              "mode": mode, "owner_id": owner_id, "ttl_s": ttl_s})


def _write_selector_body(request_id, nonce, value, ownership):
    return {
        **_identity(), "request_id": request_id, "nonce": nonce,
        "register_address": 0x6044, "quantity": 1, "function_code": 16,
        "words": [value], "ownership": ownership,
    }


def _fc16(serial):
    return [request for request in serial.writes if request[1] == 0x10]


def test_gateway_commissioning_credential_and_two_write_limit_end_to_end(tmp_path):
    with _running_selector_gateway(tmp_path) as gw:
        port = gw["port"]
        # Manual and autonomous credentials cannot acquire commissioning scope.
        for token in (gw["manual"], gw["autonomous"]):
            status, env = _acquire_lease(
                port, mode="commissioning_control", owner_id="bad", token=token)
            assert status == 403 and env["error_category"] in (
                "command_credential_scope_mismatch", "authentication_error")
        # Autonomous ownership must be released before commissioning acquire;
        # no bypass/takeover/revoke occurs.
        status, env = _acquire_lease(
            port, mode="autonomous_control", owner_id="ems-controller",
            token=gw["autonomous"])
        assert status == 200 and env["ownership"]["mode"] == "autonomous_control"
        auto_lease = {k: env["ownership"][k]
                      for k in ("lease_id", "owner_id", "mode")}
        status, env = _acquire_lease(
            port, mode="commissioning_control", owner_id="pcu-tx-1",
            token=gw["commission"])
        assert status == 409 and env["error_category"] == "command_ownership_conflict"
        assert gw["store"].status()["active"]["inverter_1"]["owner_id"] == "ems-controller"
        # Release autonomous via its own credential.
        status, env = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
            token=gw["autonomous"],
            body={**_identity(), "request_id": "rel-auto",
                  "lease_id": auto_lease["lease_id"],
                  "owner_id": auto_lease["owner_id"],
                  "mode": auto_lease["mode"]})
        assert status == 200 and env["ownership"]["released"] is True
        status, env = _acquire_lease(
            port, mode="commissioning_control", owner_id="pcu-tx-1",
            token=gw["commission"])
        assert status == 200
        lease = {k: env["ownership"][k] for k in ("lease_id", "owner_id", "mode")}
        assert lease["mode"] == "commissioning_control"
        assert env["ownership"]["commissioning_selector_write_count"] == 0
        # Manual/autonomous credentials still cannot write 0x6044 under their
        # scopes, and commissioning token cannot write the mode rule.
        status, env = _http(
            port, "POST", WRITE_ENDPOINT, token=gw["manual"],
            body=_write_selector_body("manual-sel", "manual-nonce", 2, lease))
        assert status == 403 and env["error_category"] in (
            "register_not_allowed", "command_credential_scope_mismatch")
        assert _fc16(gw["serial"]) == []
        status, env = _http(
            port, "POST", WRITE_ENDPOINT, token=gw["commission"],
            body={**_identity(), "request_id": "comm-mode", "nonce": "comm-mode-n",
                  "register_address": 0x1110, "quantity": 1,
                  "function_code": 16, "words": [3], "ownership": lease})
        assert status == 403 and env["error_category"] in (
            "register_not_allowed", "command_credential_scope_mismatch")
        assert _fc16(gw["serial"]) == []
        # Exact two selector writes under one commissioning lease.
        for index, value in enumerate((2, 1), start=1):
            status, env = _http(
                port, "POST", WRITE_ENDPOINT, token=gw["commission"],
                body=_write_selector_body(f"comm-sel-{index}",
                                          f"comm-nonce-{index}", value, lease))
            assert status == 200, env
            assert env["write_acknowledged"] is True
            assert env["physical_transmission"] is True
            assert env["readback_raw_words"] == [value]
            assert env["register_address"] == 0x6044
            assert env["quantity"] == 1 and env["function_code"] == 16
            assert env["words"] == [value]
        assert [request[1] for request in _fc16(gw["serial"])] == [0x10, 0x10]
        status, env = _http(
            port, "POST", WRITE_ENDPOINT, token=gw["commission"],
            body=_write_selector_body("comm-sel-3", "comm-nonce-3", 2, lease))
        assert status == 403
        assert env["error_category"] == "commissioning_write_limit_exceeded"
        assert env["physical_transmission"] is False
        assert len(_fc16(gw["serial"])) == 2
        ownership = gw["store"].status()
        assert ownership["active"]["inverter_1"][
            "commissioning_selector_write_count"] == 2
        # Commissioning readback works; normal read-only FC03 stays independent.
        status, env = _http(
            port, "POST", READBACK_ENDPOINT, token=gw["commission"],
            body={**_identity(), "request_id": "comm-rb",
                  "register_address": 0x6044, "quantity": 1,
                  "ownership": lease})
        assert status == 200 and env["raw_words"] == [1]
        status, env = _http(
            port, "POST", READ_ENDPOINT, token=gw["read"],
            body={"protocol": PROTOCOL_VERSION, "request_id": "normal-read",
                  "channel": "inverter_1", "slave_id": 1,
                  "register_address": 0x0404, "quantity": 1})
        assert status == 200 and env["request_status"] == "success"
        # Release and verify stale lease is revoked.
        status, env = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
            token=gw["commission"],
            body={**_identity(), "request_id": "rel-comm",
                  "lease_id": lease["lease_id"],
                  "owner_id": lease["owner_id"], "mode": lease["mode"]})
        assert status == 200 and env["ownership"]["released"] is True
        status, env = _http(
            port, "POST", WRITE_ENDPOINT, token=gw["commission"],
            body=_write_selector_body("comm-sel-after", "comm-nonce-after", 1, lease))
        assert status == 403 and env["error_category"] == "command_ownership_revoked"


def test_selector_restoration_journal_durability_crash_and_uncertain_ack(tmp_path):
    auth = load_pcu_commissioning_authorization(_write_authorization(tmp_path))
    journal = SelectorRestorationJournal(tmp_path / "selector-journal.json")
    assert journal.pending_restoration() is False
    record = journal.begin_transaction(
        transaction_id="tx-1", authorization=auth, original_selector=1,
        population=2, original_identity_raw_words=list(STAGE1_IDENTITY))
    assert record["selector_writes_used"] == 0
    assert record["restoration_required"] is False
    assert journal.pending_restoration() is True
    # A second new transaction refuses while the journal is open.
    with pytest.raises(PcuCommissioningError, match="unresolved"):
        journal.begin_transaction(
            transaction_id="tx-2", authorization=auth, original_selector=1,
            population=2, original_identity_raw_words=list(STAGE1_IDENTITY))
    # Reservation is persisted before transmission and sets obligation.
    record = journal.reserve_selector_write(
        transaction_id="tx-1", value=2, action="select_target")
    assert record["selector_writes_used"] == 1
    assert record["remaining_selector_writes"] == 1
    assert record["restoration_required"] is True
    assert record["selector_writes"][0]["state"] == "reserved_before_transmission"
    reloaded = SelectorRestorationJournal(tmp_path / "selector-journal.json").load()
    assert reloaded["selector_writes"][0]["state"] == "reserved_before_transmission"
    assert reloaded["restoration_required"] is True
    # Simulate uncertain acknowledgement and a crash before restore.
    record = journal.record_selector_write_outcome(
        transaction_id="tx-1", value=2, action="select_target",
        outcome="outcome_unknown", write_acknowledged=False,
        outcome_unknown=True, definitely_not_transmitted=False,
        error="timeout", error_category="gateway_timeout")
    assert record["target_outcome_unknown"] is True
    assert journal.pending_restoration() is True
    # A recovery reservation consumes the second and final selector write.
    record = journal.reserve_selector_write(
        transaction_id="tx-1", value=1, action="restore_original_recovery")
    assert record["selector_writes_used"] == 2
    assert record["remaining_selector_writes"] == 0
    with pytest.raises(PcuCommissioningError,
                       match="maximum two selector writes"):
        journal.reserve_selector_write(
            transaction_id="tx-1", value=1, action="retry_restore")
    record = journal.record_selector_write_outcome(
        transaction_id="tx-1", value=1, action="restore_original_recovery",
        outcome="write_acknowledged", write_acknowledged=True,
        outcome_unknown=False, definitely_not_transmitted=False)
    # Obligation clears only after selector + original identity verification.
    record = journal.record_verification(
        transaction_id="tx-1", stage="recovery_after_restore",
        selector_raw_words=[1], selector_matches_original=True,
        identity_raw_words=list(STAGE1_IDENTITY),
        identity_matches_original=True)
    assert record["restoration_required"] is False
    assert record["restoration_verified"] is True
    assert record["status"] == "completed"
    assert journal.pending_restoration() is False
    # Reusing the same consumed authorization is refused even after completion.
    with pytest.raises(PcuCommissioningError, match="already been consumed"):
        journal.begin_transaction(
            transaction_id="tx-reuse", authorization=auth,
            original_selector=1, population=2,
            original_identity_raw_words=list(STAGE1_IDENTITY))
    # Digest corruption fails closed.
    raw = json.loads((tmp_path / "selector-journal.json").read_text())
    raw["original_selector"] = 2
    (tmp_path / "selector-journal.json").write_text(json.dumps(raw))
    with pytest.raises(PcuCommissioningError, match="digest mismatch"):
        journal.load()


class CommissioningFakeGatewayClient:
    """In-memory command client enforcing gateway ownership/write semantics."""

    def __init__(self, transport, *, initial_autonomous=True,
                 fail_restore=False, stale_buffer=False):
        self.transport = transport
        self.active_leases = []
        if initial_autonomous:
            self.active_leases.append({
                "lease_id": "auto-lease", "channel": "inverter_1",
                "slave_id": 1, "device_id": "inverter_home",
                "firmware": "V120005", "protocol_version": "01.36",
                "mode": "autonomous_control", "owner_id": "ems-controller",
                "ttl_s": 30.0, "active": True,
            })
        self.acquired = []
        self.released = []
        self.writes = []
        self.renewals = 0
        self._own = None
        self._write_count = 0
        self.fail_restore = fail_restore
        self.stale_buffer = stale_buffer

    def ownership_status(self):
        return {"ownership_enforced": True,
                "active_leases": [dict(item) for item in self.active_leases]}

    def acquire_ownership(self, *, owner_id, ttl_s=120.0, reason=None):
        if self.active_leases:
            raise PcuSelectorCommandClientError(
                "channel command ownership conflict",
                category="command_ownership_conflict",
                serial_write_attempted=False)
        lease = {
            "lease_id": "commission-lease-1", "channel": "inverter_1",
            "slave_id": 1, "device_id": "inverter_home",
            "firmware": "V120005", "protocol_version": "01.36",
            "mode": "commissioning_control", "owner_id": owner_id,
            "ttl_s": ttl_s, "active": True,
            "commissioning_selector_write_count": 0,
        }
        self._own = lease
        self.active_leases = [lease]
        self.acquired.append((owner_id, ttl_s, reason))
        return {"ownership": dict(lease), "renewed": False}

    def renew_ownership(self, *, ttl_s=120.0, reason=None):
        if self._own is None or self._own not in self.active_leases:
            raise PcuSelectorCommandClientError(
                "ownership missing", category="command_ownership_missing",
                serial_write_attempted=False)
        self.renewals += 1
        return {"ownership": dict(self._own), "renewed": True}

    def release_ownership(self, *, reason=None):
        if self._own is None:
            return None
        lease = dict(self._own)
        self.active_leases = [l for l in self.active_leases
                              if l.get("lease_id") != lease["lease_id"]]
        self._own = None
        self.released.append(reason)
        return {"ownership": {**lease, "released": True}}

    def write_selector(self, value, *, request_id=None, nonce=None):
        if self._own is None:
            raise PcuSelectorCommandClientError(
                "ownership required", category="command_ownership_required",
                serial_write_attempted=False)
        if self._write_count >= 2:
            raise PcuSelectorCommandClientError(
                "two selector writes already used",
                category="commissioning_write_limit_exceeded",
                serial_write_attempted=False)
        if value == 1 and self.fail_restore:
            self._write_count += 1
            self._own["commissioning_selector_write_count"] = self._write_count
            self.writes.append((value, "uncertain"))
            raise PcuSelectorCommandClientError(
                "restoration timeout outcome uncertain",
                category="gateway_timeout", outcome_unknown=True,
                serial_write_attempted=True)
        self._write_count += 1
        self._own["commissioning_selector_write_count"] = self._write_count
        self.transport.selector = value
        if self.stale_buffer and value == 2:
            self.transport.force_stale_target_identity = True
        self.writes.append((value, "ok"))
        return {
            "request_status": "success", "outcome": "write_acknowledged",
            "write_acknowledged": True, "outcome_unknown": False,
            "physical_transmission": True, "response_received_at": None,
            "raw_request_hex": f"01 10 60 44 00 01 02 00 {value:02X}",
            "raw_response_hex": "01 10 60 44 00 01",
            "readback_raw_words": [value],
        }


class FakeControllerHandover:
    def __init__(self, gateway_client):
        self.gateway_client = gateway_client
        self.state = "active_regulation"
        self.ownership_held = True
        self.calls = []
        self.restoration = {
            "restoration_required": True,
            "restoration_verified": False,
            "original_snapshot_present": True,
            "original_snapshot_digest": "synthetic-stage1-ems-digest",
        }

    def status(self):
        return {
            "state": self.state,
            "configuration": {
                "desired": {"mode": 3, "gdes_w": 0, "blo_w": 100,
                            "bup_w": 400, "timeout_s": 0,
                            "timeout_action": 0},
                "actual": {"mode": 3, "gdes_w": 0, "blo_w": 100,
                           "bup_w": 400, "timeout_s": 0,
                           "timeout_action": 0, "mode_label": "passive"},
                "status": "matches",
            },
            "profile": {
                "desired": {"mode": 3, "gdes_w": 0, "blo_w": 100,
                            "bup_w": 400, "timeout_s": 0,
                            "timeout_action": 0},
            },
            "execution": {"state": self.state,
                          "ownership_held": self.ownership_held,
                          "restoration_required": True,
                          "restoration_verified": False,
                          "original_snapshot": {
                              "present": True,
                              "digest": "synthetic-stage1-ems-digest"}},
        }

    def manual_control(self):
        self.calls.append("manual_control")
        if self.state != "manual_ownership":
            self.state = "manual_ownership"
            self.ownership_held = False
            self.gateway_client.active_leases = []
        return {"performed": True, "state": self.state,
                "ownership_released": True,
                "restoration_preserved": self.restoration}

    def resume_autonomous(self):
        self.calls.append("resume_autonomous")
        assert self.gateway_client.active_leases == []
        self.state = "active_regulation"
        self.ownership_held = True
        return {"resumed": True, "state": self.state,
                "profile": {"mode": 3, "gdes_w": 0, "blo_w": 100,
                            "bup_w": 400, "timeout_s": 0,
                            "timeout_action": 0},
                "physical_transmission": False,
                "restoration_obligation_preserved": True,
                "restoration": self.restoration}


def _stage1_modules():
    modules = {
        1: {block: list(words) for block, words in PCU_MODULES[1].items()},
        2: {block: list(words) for block, words in PCU_MODULES[2].items()},
    }
    modules[1]["identity"] = list(STAGE1_IDENTITY)
    modules[2]["identity"] = [2] + _ascii_words("TEST-PCU-0002")
    return modules


class CommissioningFakeTransport(PcuFakeTransport):
    def __init__(self, **kwargs):
        kwargs.setdefault("modules", _stage1_modules())
        super().__init__(**kwargs)
        self.force_stale_target_identity = False

    def _module_id_for_read(self):
        if self.selector == 2 and self.force_stale_target_identity:
            return 1
        return self.selector

    def write_holding_register(self, *args, **kwargs):
        raise AssertionError("live adapter must use dedicated command client")

    def write_multiple_registers(self, *args, **kwargs):
        raise AssertionError("live adapter must use dedicated command client")


def _live_owner(tmp_path, transport):
    config = load_local_acquisition_config(
        _write_local_config(tmp_path, pcu_interval_s=30.0))
    clock = FakeClock()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic)
    transport.advance_clock = lambda seconds: clock.advance(seconds)
    return owner, clock


def test_live_commissioning_coordination_capture_energy_and_restoration(tmp_path):
    transport = CommissioningFakeTransport()
    owner, _ = _live_owner(tmp_path, transport)
    auth = load_pcu_commissioning_authorization(_write_authorization(tmp_path))
    client = CommissioningFakeGatewayClient(transport)
    controller = FakeControllerHandover(client)
    journal = SelectorRestorationJournal(tmp_path / "selector-journal.json")
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        preflight = coordinator.preflight()
        assert preflight["ready"] is True
        result = coordinator.run()
        assert result["request_status"] == "success", result
        assert result["outcome"] == "success" and result["ok"] is True
        assert result["offline"] is False
        assert result["live_selector_write_authorized"] is True
        assert result["authorization_id"] == auth.authorization_id
        # Coordinated handover: manual release happens before commissioning
        # acquire; autonomous resume occurs only after restore verification.
        assert controller.calls == ["manual_control", "resume_autonomous"]
        assert len(client.acquired) == 1
        assert client.acquired[0][0].startswith("pcu-commissioning:")
        assert client.writes == [(2, "ok"), (1, "ok")]
        assert len(client.released) == 1
        assert result["modules"]["1"]["identity"]["raw_words"] == STAGE1_IDENTITY
        assert result["modules"]["2"]["identity"]["serial_ascii"] == "TEST-PCU-0002"
        assert result["modules"]["1"]["electrical"]["raw_words"] == [
            3990, 533, 1, 10]
        assert result["modules"]["2"]["state_temperature"]["raw_words"] == [
            3, 24, 25]
        assert result["modules"]["2"]["electrical"]["raw_words"] == [
            3995, 530, 0xFFFE, 20]
        assert result["restoration_verified"] is True
        assert result["restoration_required"] is False
        journal_record = result["commissioning"]["selector_restoration_journal"]
        assert journal_record["pending_restoration"] is False
        assert journal_record["record"]["status"] == "completed"
        assert journal_record["record"]["selector_writes_used"] == 2
        assert journal_record["record"]["restoration_verified"] is True
        assert journal_record["independent_of_ems_restoration_obligation"] is True
        assert controller.restoration["restoration_required"] is True
        assert controller.restoration["restoration_verified"] is False
        assert result["commissioning"]["controller_resume"]["resumed"] is True
        # Adjacent inverter battery/BMS telemetry preserved with raw words.
        adjacent = result["commissioning"]["adjacent_telemetry"]
        assert any(item["blocks"].get("battery", {}).get("raw_words")
                   for item in adjacent)
        assert any(item["blocks"].get("bms_realtime", {}).get("raw_words")
                   for item in adjacent)
        balance = result["energy_balance"]
        assert balance["inverter_battery"]["power_w"] == 100.0
        assert balance["pcu_modules"]["1"]["lv_power_w"] == 100.0
        assert balance["pcu_modules"]["2"]["lv_power_w"] == 200.0
        assert balance["pcu_lv_power_sum_w"] == 300.0
        assert balance["apparent_residual"]["power_word_residual_w"] == -200.0
        assert balance["apparent_residual"]["not_conversion_loss"] is True
        assert balance["timing"]["sequential_not_simultaneous"] is True
        assert any("sequential" in item for item in balance["limitations"])
        assert not any(name.startswith("integrated_pcu_2_")
                       for name in owner.runtime.energy.counters)
    finally:
        owner.close()


def test_live_commissioning_refuses_pending_journal_and_recovers_after_crash(tmp_path):
    transport = CommissioningFakeTransport()
    owner, _ = _live_owner(tmp_path, transport)
    auth_path = _write_authorization(tmp_path)
    auth = load_pcu_commissioning_authorization(auth_path)
    journal = SelectorRestorationJournal(tmp_path / "selector-journal.json")
    # Simulate a process crash after target write was transmitted/uncertain:
    # journal durable reservation/outcome exists and selector is 2.
    journal.begin_transaction(
        transaction_id="crash-tx", authorization=auth, original_selector=1,
        population=2, original_identity_raw_words=list(STAGE1_IDENTITY))
    journal.reserve_selector_write(
        transaction_id="crash-tx", value=2, action="select_target")
    journal.record_selector_write_outcome(
        transaction_id="crash-tx", value=2, action="select_target",
        outcome="outcome_unknown", write_acknowledged=False,
        outcome_unknown=True, definitely_not_transmitted=False)
    transport.selector = 2
    client = CommissioningFakeGatewayClient(
        transport, initial_autonomous=True)
    controller = FakeControllerHandover(client)
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        blocked = coordinator.run()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "pcu_restoration_journal_pending"
        assert client.writes == []
        assert transport.selector == 2
        # Supervised recovery reads selector/identity, consumes one restoration
        # write (second and final), verifies and resumes autonomous EMS.
        recovery = coordinator.recover_pending_restoration()
        assert recovery["request_status"] == "success", recovery
        assert recovery["ok"] is True
        assert recovery["outcome"] == "restoration_recovered"
        assert client.writes == [(1, "ok")]
        assert transport.selector == 1
        assert controller.calls == ["manual_control", "resume_autonomous"]
        assert journal.pending_restoration() is False
        assert recovery["journal"]["selector_writes_used"] == 2
        assert recovery["journal"]["restoration_verified"] is True
        # A fresh transaction can only start after the journal is terminal and
        # requires a fresh authorization (same authorization is consumed).
        auth2 = load_pcu_commissioning_authorization(
            _write_authorization(tmp_path, authorization_id="fresh-auth-2"))
        client2 = CommissioningFakeGatewayClient(
            transport, initial_autonomous=True)
        controller2 = FakeControllerHandover(client2)
        coordinator2 = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth2, command_client=client2,
            journal=journal, controller_handover=controller2, max_cycles=64)
        result = coordinator2.run()
        assert result["request_status"] == "success"
        assert client2.writes == [(2, "ok"), (1, "ok")]
    finally:
        owner.close()


def test_live_commissioning_identity_mismatch_restores_and_restoration_failure_is_durable(tmp_path):
    # Stale PCU 2 identity after selector 2: transaction restores once and
    # verifies journal; autonomous EMS resumes.
    (tmp_path / "identity").mkdir()
    (tmp_path / "failure").mkdir()
    transport = CommissioningFakeTransport()
    owner, _ = _live_owner(tmp_path / "identity", transport)
    auth = load_pcu_commissioning_authorization(_write_authorization(tmp_path))
    client = CommissioningFakeGatewayClient(transport, stale_buffer=True)
    controller = FakeControllerHandover(client)
    journal = SelectorRestorationJournal(tmp_path / "identity-journal.json")
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        result = coordinator.run()
        assert result["outcome"] == "identity_mismatch"
        assert result["ok"] is False
        assert client.writes == [(2, "ok"), (1, "ok")]
        assert transport.selector == 1
        assert result["restoration_verified"] is True
        assert result["commissioning"]["selector_restoration_journal"][
            "pending_restoration"] is False
        assert controller.calls == ["manual_control", "resume_autonomous"]
    finally:
        owner.close()

    # Restoration timeout/uncertain outcome: restoration obligation remains
    # durable, autonomous EMS is NOT resumed, no third selector write is made.
    transport2 = CommissioningFakeTransport()
    owner2, _ = _live_owner(tmp_path / "failure", transport2)
    client2 = CommissioningFakeGatewayClient(
        transport2, fail_restore=True)
    controller2 = FakeControllerHandover(client2)
    journal2 = SelectorRestorationJournal(tmp_path / "failure-journal.json")
    try:
        coordinator2 = PcuLiveCommissioningCoordinator(
            owner=owner2, authorization=auth, command_client=client2,
            journal=journal2, controller_handover=controller2, max_cycles=64)
        result = coordinator2.run()
        assert result["outcome"] == "restoration_failure"
        assert result["ok"] is False
        assert client2.writes == [(2, "ok"), (1, "uncertain")]
        assert journal2.pending_restoration() is True
        record = journal2.load()
        assert record["restoration_required"] is True
        assert record["restoration_verified"] is False
        assert record["selector_writes_used"] == 2
        assert result["commissioning"]["selector_restoration_journal"][
            "pending_restoration"] is True
        assert "pcu_restoration_required" in result["commissioning"]["blockers"]
        assert controller2.calls == ["manual_control"]
        assert controller2.state == "manual_ownership"
        # Recovery has no remaining write budget and refuses a third write.
        recovered = coordinator2.recover_pending_restoration()
        assert recovered["request_status"] == "failure"
        assert recovered["recovery_required"] is True
        assert "commissioning_write_limit_exceeded" in recovered["blockers"]
        assert client2.writes == [(2, "ok"), (1, "uncertain")]
    finally:
        owner2.close()


def test_energy_balance_missing_values_are_null_and_limitations_explicit():
    result = {"modules": {
        "1": {"electrical": {"raw_words": [3990, 533, 1, 10],
                             "lv_voltage_v": 53.3, "lv_current_a": 0.1,
                             "lv_power_w": 0.0,
                             "response_received_at": "2026-12-26T10:00:00+00:00"},
              "capture_order": [1], "captured_at": "2026-12-26T10:00:00+00:00"},
        "2": {"electrical": {"raw_words": [3995, 530, 0xFFFE, 20],
                             "lv_voltage_v": 53.0, "lv_current_a": -0.2,
                             "lv_power_w": 200.0,
                             "response_received_at": "2026-12-26T10:00:03+00:00"},
              "capture_order": [4], "captured_at": "2026-12-26T10:00:03+00:00"},
    }}
    adjacent = [{
        "sequence": 10,
        "generated_at": "2026-12-26T10:00:02+00:00",
        "blocks": {"battery": {
            "outcome": "success", "raw_words": [4011, 25, 10, 8, 70, 100],
            "request_started_at": "2026-12-26T10:00:01+00:00",
            "response_received_at": "2026-12-26T10:00:01.9+00:00",
            "latency_ms": 62.0}},
    }]
    balance = build_pcu_energy_balance(result, adjacent)
    assert balance["inverter_battery"]["power_w"] == 100.0
    assert balance["pcu_lv_power_sum_w"] == 200.0
    assert balance["pcu_lv_voltage_times_current_sum_w"] == pytest.approx(
        53.3 * 0.1 + 53.0 * -0.2)
    assert balance["residual_inverter_minus_pcu_lv_power_sum_w"] == -100.0
    assert balance["timing"]["max_observed_skew_s"] == pytest.approx(3.0)
    assert balance["timing"]["sequential_not_simultaneous"] is True
    assert "not conversion loss" in balance["apparent_residual"]["definition"]
    assert balance["resolution"]["pcu_lv_power_w_per_lsb"] == 10.0
    assert len(balance["limitations"]) >= 4
    missing = build_pcu_energy_balance({"modules": {}}, [])
    assert missing["inverter_battery"]["power_w"] is None
    assert missing["pcu_lv_power_sum_w"] is None
    assert missing["residual_inverter_minus_pcu_lv_power_sum_w"] is None


def test_controller_handover_client_enforces_profile_restoration_and_no_write_resume(tmp_path):
    token = _write_token(tmp_path / "controller-config.token", "controller-token")
    client = EmsControllerHandoverClient(
        address="127.0.0.1", port=18090, config_token_file=token,
        status_token_file=token)
    state = {
        "state": "active_regulation",
        "ownership_held": True,
        "configuration": {
            "desired": {"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                        "timeout_s": 0, "timeout_action": 0},
            "actual": {"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                       "timeout_s": 0, "timeout_action": 0,
                       "mode_label": "passive"},
            "status": "matches",
        },
        "execution": {
            "state": "active_regulation",
            "active_regulation": True,
            "regulation_confirmed": True,
            "recovery_required": False,
            "restoration_required": True,
            "restoration_verified": False,
            "restoration_failed": False,
            "unresolved_write": None,
            "ownership_held": True,
            "authorization": {"valid": True},
            "ownership": {
                "held": True, "mode": "autonomous_control",
                "owner_id": "ems-autonomous:inverter_home:1",
            },
            "original_snapshot": {"present": True,
                                  "digest": "ems-digest-1"},
            "optional_operation_readiness": {
                "contract": "ems_optional_operation_readiness_v1",
                "ready": True, "blockers": [],
                "state": "active_regulation",
                "active_regulation": True,
                "regulation_confirmed": True,
                "authorization_valid": True,
                "ownership_held": True,
                "ownership_mode": "autonomous_control",
                "owner_id": "ems-autonomous:inverter_home:1",
                "generation": 1,
                "unresolved_write": False,
                "recovery_obligation_present": False,
                "restoration_failed": False,
                "normal_restoration_obligation_present": True,
                "supervision": {
                    "healthy": True, "fresh": True,
                    "age_s": 0.2, "max_age_s": 60.0,
                    "last_successful_supervision_at":
                        "2026-12-26T10:00:00+00:00",
                },
                "last_successful_supervision_at":
                    "2026-12-26T10:00:00+00:00",
            },
        },
    }
    calls = []

    class FakeTransportClient(EmsControllerHandoverClient):
        def _request(self, method, path, payload=None):
            calls.append((method, path, dict(payload or {})))
            if path == "/v1/status":
                return json.loads(json.dumps({
                    "state": state["state"],
                    "configuration": state["configuration"],
                    "profile": {"desired": state["configuration"]["desired"]},
                    "execution": state["execution"],
                }))
            if path == "/v1/actions/manual-control":
                state["state"] = "manual_ownership"
                state["ownership_held"] = False
                state["execution"].update({
                    "state": "manual_ownership", "ownership_held": False})
                return {"request_status": "success",
                        "state": "manual_ownership",
                        "execution": state["execution"]}
            if path == "/v1/actions/start":
                state["state"] = "active_regulation"
                state["ownership_held"] = True
                state["execution"].update({
                    "state": "active_regulation",
                    "active_regulation": True,
                    "regulation_confirmed": True,
                    "recovery_required": False,
                    "restoration_required": True,
                    "restoration_failed": False,
                    "unresolved_write": None,
                    "ownership_held": True,
                    "authorization": {"valid": True},
                    "ownership": {
                        "held": True, "mode": "autonomous_control",
                        "owner_id": "ems-autonomous:inverter_home:1",
                    },
                    "optional_operation_readiness": {
                        "contract": "ems_optional_operation_readiness_v1",
                        "ready": True, "blockers": [],
                        "state": "active_regulation",
                        "active_regulation": True,
                        "regulation_confirmed": True,
                        "authorization_valid": True,
                        "ownership_held": True,
                        "ownership_mode": "autonomous_control",
                        "owner_id": "ems-autonomous:inverter_home:1",
                        "generation": 1,
                        "unresolved_write": False,
                        "recovery_obligation_present": False,
                        "restoration_failed": False,
                        "normal_restoration_obligation_present": True,
                        "supervision": {
                            "healthy": True, "fresh": True,
                            "age_s": 0.2, "max_age_s": 60.0,
                            "last_successful_supervision_at":
                                "2026-12-26T10:00:10+00:00",
                        },
                        "last_successful_supervision_at":
                            "2026-12-26T10:00:10+00:00",
                    },
                })
                return {"request_status": "success",
                        "state": "active_regulation",
                        "execution": state["execution"],
                        "physical_transmission": False}
            raise AssertionError(path)

    client._request = FakeTransportClient._request.__get__(client, type(client))
    manual = client.manual_control()
    assert manual["performed"] is True and manual["state"] == "manual_ownership"
    resumed = client.resume_autonomous()
    assert resumed["resumed"] is True
    assert resumed["restoration_obligation_preserved"] is True
    assert resumed["physical_transmission"] is False
    assert state["execution"]["restoration_required"] is True
    assert state["execution"]["restoration_verified"] is False
    # A stale/unconfirmed active status is insufficient for autonomous resume.
    state["state"] = "manual_ownership"
    state["configuration"]["actual"]["mode"] = 3
    state["execution"].update({
        "state": "active_regulation", "active_regulation": True,
        "regulation_confirmed": False,
        "optional_operation_readiness": {
            "contract": "ems_optional_operation_readiness_v1",
            "ready": False, "blockers": ["regulation_not_confirmed"]}})
    calls.clear()
    original_request = client._request
    def start_unconfirmed(method, path, payload=None):
        return {"request_status": "success",
                "state": "active_regulation",
                "execution": state["execution"],
                "physical_transmission": False}
    # Only override the POST start; status still comes from the normal fake.
    def dispatch(method, path, payload=None):
        if path == "/v1/actions/start":
            return start_unconfirmed(method, path, payload)
        return original_request(method, path, payload)
    client._request = dispatch
    with pytest.raises(PcuCommissioningError, match="regulation_confirmed"):
        client.resume_autonomous()
    # Inconsistent ready=true payload with blockers/restoration failure must
    # also fail closed (not only the top-level regulation_confirmed flag).
    state["execution"].update({
        "state": "active_regulation", "active_regulation": True,
        "regulation_confirmed": True,
        "optional_operation_readiness": {
            **state["execution"]["optional_operation_readiness"],
            "ready": True, "blockers": ["supervision_stale"],
        },
    })
    client._request = dispatch
    with pytest.raises(PcuCommissioningError, match="blockers"):
        client.resume_autonomous()
    state["execution"].update({
        "restoration_failed": True,
        "optional_operation_readiness": {
            **state["execution"]["optional_operation_readiness"],
            "blockers": [],
        },
    })
    with pytest.raises(PcuCommissioningError, match="restoration_failed"):
        client.resume_autonomous()
    client._request = original_request
    # Already manual does not repeat the action.
    state["state"] = "manual_ownership"
    state["ownership_held"] = False
    state["execution"].update({
        "state": "manual_ownership", "ownership_held": False})
    calls.clear()
    again = client.manual_control()
    assert again["performed"] is False
    assert calls == [("GET", "/v1/status", {})]
    # Profile mismatch refuses autonomous resume before any POST.
    state["state"] = "manual_ownership"
    state["configuration"]["actual"]["mode"] = 4
    calls.clear()
    with pytest.raises(PcuCommissioningError, match="EMS desired/actual profile"):
        client.resume_autonomous()
    assert all(path != "/v1/actions/start" for _m, path, _p in calls)


def test_live_commissioning_target_write_not_transmitted_verifies_without_restore(tmp_path):
    transport = CommissioningFakeTransport()
    owner, _ = _live_owner(tmp_path, transport)
    auth = load_pcu_commissioning_authorization(_write_authorization(tmp_path))
    client = CommissioningFakeGatewayClient(transport)
    # Make the target write fail with explicit not-transmitted outcome.
    original_write = client.write_selector

    def failing_target(value, **kwargs):
        if value == 2:
            exc = PcuSelectorCommandClientError(
                "gateway rejected before serial transmission",
                category="gateway_busy", outcome_unknown=False,
                serial_write_attempted=False)
            raise exc
        return original_write(value, **kwargs)

    client.write_selector = failing_target
    controller = FakeControllerHandover(client)
    journal = SelectorRestorationJournal(tmp_path / "selector-journal.json")
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        result = coordinator.run()
        assert result["request_status"] == "failure"
        assert result["restoration_verified"] is True
        # The transaction verified selector + original identity instead of
        # blindly issuing a restoration write; only the reserved target attempt
        # consumed one write budget slot.
        assert client.writes == []
        assert transport.selector == 1
        record = journal.load()
        assert record["selector_writes_used"] == 1
        assert record["restoration_required"] is False
        assert record["restoration_verified"] is True
        assert controller.calls == ["manual_control", "resume_autonomous"]
    finally:
        owner.close()


def test_local_commissioning_endpoint_is_opt_in_and_requires_dedicated_token(tmp_path):
    import urllib.error
    import urllib.request
    from dataclasses import replace
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    from ari_sofar.local_acquisition.config import LocalPcuCommissioningConfig

    transport = CommissioningFakeTransport()
    owner, _ = _live_owner(tmp_path, transport)
    try:
        # Default config has commissioning disabled and no token accepted.
        assert owner.config.pcu_commissioning.enabled is False
        disabled_api = LocalAcquisitionApi(
            replace(owner.config.api, port=0), owner).start()
        try:
            url = f"http://127.0.0.1:{disabled_api.port}/v1/pcu-commissioning/run"
            req = urllib.request.Request(
                url, method="POST", data=b"{}",
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer "
                         + (tmp_path / "api.token").read_text().strip()})
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                urllib.request.urlopen(req, timeout=4)
            assert excinfo.value.code == 404
        finally:
            disabled_api.stop()
        commission_token = _write_token(
            tmp_path / "local_commissioning.token", "local-commission-token")
        read_token = (tmp_path / "api.token").read_text().strip()
        pcu_config = LocalPcuCommissioningConfig(
            enabled=True,
            authorization_file=str(tmp_path / "missing-authorization.json"),
            journal_file=str(tmp_path / "journal.json"),
            token_file=commission_token,
            controller_address="127.0.0.1", controller_port=18090,
            controller_config_token_file=str(tmp_path / "controller.token"),
            controller_status_token_file=str(tmp_path / "controller-status.token"))
        api = LocalAcquisitionApi(
            replace(owner.config.api, port=0), owner,
            pcu_commissioning_config=pcu_config).start()
        try:
            url = f"http://127.0.0.1:{api.port}/v1/pcu-commissioning/preflight"
            # Snapshot/read token cannot invoke commissioning endpoint.
            req = urllib.request.Request(
                url, method="POST", data=b"{}",
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {read_token}"})
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                urllib.request.urlopen(req, timeout=4)
            assert excinfo.value.code == 401
            # Dedicated token reaches authorization load, which fails closed.
            req = urllib.request.Request(
                url, method="POST", data=b"{}",
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer local-commission-token"})
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                urllib.request.urlopen(req, timeout=4)
            assert excinfo.value.code == 409
            body = json.loads(excinfo.value.read())
            assert body["request_status"] == "failure"
            assert body["error_category"] == "configuration_error"
            # Arbitrary request body/fields are rejected.
            req = urllib.request.Request(
                url, method="POST",
                data=json.dumps({"authorization_file": "/tmp/other"}).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer local-commission-token"})
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                urllib.request.urlopen(req, timeout=4)
            assert excinfo.value.code == 400
        finally:
            api.stop()
    finally:
        owner.close()


def test_real_selector_command_client_acquires_writes_twice_and_releases(tmp_path):
    gateway_dir = tmp_path / "gateway"
    gateway_dir.mkdir()
    with _running_selector_gateway(gateway_dir) as gw:
        # token_files order = read, manual, commission, autonomous
        payload = _write_authorization(tmp_path, **{
            "gateway_port": gw["port"],
            "command_token_file": gw["token_files"][2],
        })
        auth = load_pcu_commissioning_authorization(payload)
        client = PcuSelectorCommandClient(
            address="127.0.0.1", port=gw["port"],
            token_file=auth.command_token_file, network_timeout_s=5.0)
        # Autonomous lease blocks commissioning acquire without bypass.
        status, env = _acquire_lease(
            gw["port"], mode="autonomous_control", owner_id="ems",
            token=gw["autonomous"])
        assert status == 200
        with pytest.raises(PcuSelectorCommandClientError) as excinfo:
            client.acquire_ownership(owner_id="pcu-real", ttl_s=60.0)
        assert excinfo.value.category == "command_ownership_conflict"
        lease = {k: env["ownership"][k] for k in ("lease_id", "owner_id", "mode")}
        status, env = _http(
            gw["port"], "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
            token=gw["autonomous"],
            body={**_identity(), "request_id": "rel-real-ems",
                  "lease_id": lease["lease_id"], "owner_id": lease["owner_id"],
                  "mode": lease["mode"]})
        assert status == 200
        acquired = client.acquire_ownership(
            owner_id="pcu-real", ttl_s=60.0, reason="real client test")
        assert acquired["ownership"]["mode"] == "commissioning_control"
        second = client.write_selector(2, request_id="real-sel-2")
        assert second["write_acknowledged"] is True
        assert second["readback_raw_words"] == [2]
        restore = client.write_selector(1, request_id="real-sel-1")
        assert restore["readback_raw_words"] == [1]
        with pytest.raises(PcuSelectorCommandClientError) as excinfo:
            client.write_selector(2, request_id="real-sel-3")
        assert excinfo.value.category == "commissioning_write_limit_exceeded"
        assert excinfo.value.serial_write_attempted is False
        assert len(_fc16(gw["serial"])) == 2
        client.release_ownership(reason="complete")
        assert client.ownership is None
        assert gw["store"].status()["active_leases"] == []
        # Readback helper works under a fresh lease.
        client2 = PcuSelectorCommandClient(
            address="127.0.0.1", port=gw["port"],
            token_file=auth.command_token_file, network_timeout_s=5.0)
        client2.acquire_ownership(owner_id="pcu-real-2", ttl_s=60.0)
        assert client2.readback_selector()["raw_words"] == [1]
        client2.release_ownership(reason="done")
