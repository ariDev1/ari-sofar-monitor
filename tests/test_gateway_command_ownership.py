"""Focused synthetic Phase 5B gateway command ownership enforcement tests.

All gateways, serial fixtures, ownership leases, local acquisition owners and
controller states are isolated in-memory/temporary locations. No real serial
port, production gateway, inverter, service, database or network endpoint is
touched.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import json
import threading
import time
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestServer

from ari_sofar.command import recovery
from ari_sofar.command.unbalanced_support import (
    PhysicalCommandClient, PhysicalCommandError, PhysicalCommandTransportError,
)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.interactive import InteractiveControlManager
from ari_sofar.ems_controller.config import load_controller_config
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    AutonomousGatewayWriteClient, load_autonomous_authorization,
)
from ari_sofar.gateway.config import load_gateway_config
from ari_sofar.gateway.ownership import (
    CommandOwnershipClient, CommandOwnershipClientError, CommandOwnershipStore,
)
from ari_sofar.gateway.protocol import (
    COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
    COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
    COMMAND_OWNERSHIP_REVOKE_ENDPOINT,
    COMMAND_OWNERSHIP_STATUS_ENDPOINT,
    PROTOCOL_VERSION, READBACK_ENDPOINT, READ_ENDPOINT, WRITE_ENDPOINT,
)
from ari_sofar.gateway.server import create_gateway_app
from ari_sofar.local_acquisition.ownership import AUTONOMOUS_CONTROL
from test_control_recovery import _authorization, _capture
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, FakeOwnership, _controller, encode_schedule,
)
from test_ems_controller import ReadOnlyFakeTransport
from test_shared_acquisition import FakeClock as SharedFakeClock, _owner
from test_unbalanced_support_physical import (
    CommandSerial, CommandSerialFactory, _gateway_config_files, _http,
)


class StoreClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@contextmanager
def _running_command_gateway(tmp_path, *, serial=None, rules=None,
                             store=None, serial_factory=None,
                             register_address=0x1110,
                             allowed_values=(0, 3),
                             command_token="write-token",
                             autonomous_token=None):
    config_path, read_token, command_token_file, serial_path = \
        _gateway_config_files(
            tmp_path, register_address=register_address,
            allowed_values=allowed_values, rules=rules)
    autonomous_token_file = None
    if autonomous_token is not None:
        autonomous_token_file = tmp_path / "autonomous.token"
        autonomous_token_file.write_text(autonomous_token + "\n")
        autonomous_token_file.chmod(0o600)
        text = config_path.read_text()
        text = text.replace(
            "[command]\n",
            f'[command]\nautonomous_token_file = "{autonomous_token_file}"\n',
            1)
        config_path.write_text(text)
    config = load_gateway_config(config_path)
    fake_serial = serial or CommandSerial(mode_value=0)
    factory = serial_factory or CommandSerialFactory(fake_serial)
    ownership_store = store or CommandOwnershipStore()
    app = create_gateway_app(
        config, token="read-token", command_token=command_token,
        autonomous_command_token=autonomous_token,
        serial_factories={"inverter_1": factory},
        ownership_store=ownership_store)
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
        time.sleep(0.02)
    try:
        yield {
            "port": ready["port"], "store": ownership_store,
            "serial": fake_serial, "command_token": command_token_file,
            "autonomous_token": autonomous_token_file,
            "read_token": read_token,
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


def _acquire(port, *, mode="manual_control", owner_id="owner-1",
             ttl_s=30.0, token="write-token"):
    status, envelope = _http(
        port, "POST", COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, token=token,
        body={**_identity(), "request_id": f"own-{mode}-{owner_id}",
              "mode": mode, "owner_id": owner_id, "ttl_s": ttl_s})
    return status, envelope


def _mode_and_schedule_rules():
    return [
        {"register_address": 0x1110, "allowed_values": [0, 3]},
        {"register_address": 0x1187, "width": 6, "gdes_min_w": -500,
         "gdes_max_w": 400, "blo_min_w": -200, "blo_max_w": 400,
         "bup_min_w": 0, "bup_max_w": 400, "require_blo_le_bup": True},
    ]


def _lease_ref(envelope):
    lease = envelope["ownership"]
    return {"lease_id": lease["lease_id"], "owner_id": lease["owner_id"],
            "mode": lease["mode"]}


def _write_body(*, request_id, nonce, words=(3,), ownership=None,
                register_address=0x1110, quantity=1):
    body = {**_identity(), "request_id": request_id, "nonce": nonce,
            "register_address": register_address, "quantity": quantity,
            "function_code": 16, "words": list(words)}
    if ownership is not None:
        body["ownership"] = ownership
    return body


def _readback_body(*, request_id, ownership=None,
                   register_address=0x1110, quantity=1):
    body = {**_identity(), "request_id": request_id,
            "register_address": register_address, "quantity": quantity}
    if ownership is not None:
        body["ownership"] = ownership
    return body


def _fc16_requests(serial):
    return [request for request in serial.writes if request[1] == 0x10]


def test_gateway_command_ownership_lifecycle_rejections_and_read_independence(
        tmp_path):
    clock = StoreClock()
    store = CommandOwnershipStore(clock=clock)
    serial = CommandSerial(mode_value=0)
    serial.registers[0x0404] = 2
    with _running_command_gateway(
            tmp_path, serial=serial, store=store,
            rules=_mode_and_schedule_rules(),
            autonomous_token="autonomous-token") as gateway:
        port = gateway["port"]
        # Auth remains separate: read token cannot acquire command ownership.
        status, envelope = _acquire(port, token="read-token")
        assert status == 401 and envelope["error_category"] == "authentication_error"
        # Missing ownership fields fail closed before any serial dispatch.
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token="write-token",
            body=_readback_body(request_id="rb-missing"))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_required"
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-missing", nonce="n-missing"))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_required"
        assert _fc16_requests(serial) == []

        status, envelope = _acquire(port, mode="manual_control", owner_id="m1")
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["physical_transmission"] is False
        manual_lease = _lease_ref(envelope)
        # Same owner/mode renews the same lease; competing autonomous acquire
        # is refused without changing the active manual lease.
        status, renewed = _acquire(port, mode="manual_control", owner_id="m1")
        assert status == 200 and renewed["renewed"] is True
        assert renewed["ownership"]["lease_id"] == manual_lease["lease_id"]
        status, conflict = _acquire(port, mode="autonomous_control",
                                    owner_id="controller",
                                    token="autonomous-token")
        assert status == 409
        assert conflict["error_category"] == "command_ownership_conflict"
        status, conflict2 = _acquire(port, mode="manual_control",
                                     owner_id="m2")
        assert status == 409
        assert conflict2["error_category"] == "command_ownership_conflict"

        # Mismatched leases/credential scopes are rejected before serial action.
        for bad, expected in (
                ({"lease_id": "wrong", "owner_id": "m1",
                  "mode": "manual_control"}, "command_ownership_mismatch"),
                ({"lease_id": manual_lease["lease_id"], "owner_id": "m2",
                  "mode": "manual_control"}, "command_ownership_mismatch"),
                ({"lease_id": manual_lease["lease_id"], "owner_id": "m1",
                  "mode": "autonomous_control"},
                 "command_credential_scope_mismatch")):
            status, envelope = _http(
                port, "POST", WRITE_ENDPOINT, token="write-token",
                body=_write_body(request_id=f"w-bad-{bad['owner_id']}-"
                                 f"{bad['mode']}-{bad['lease_id']}",
                                 nonce=f"n-bad-{bad['owner_id']}-{bad['mode']}",
                                 ownership=bad))
            assert status == 403
            assert envelope["error_category"] == expected
            assert envelope["physical_transmission"] is False
        assert _fc16_requests(serial) == []

        # Valid manual command readback/write under the active lease succeeds.
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token="write-token",
            body=_readback_body(request_id="rb-manual",
                                ownership=manual_lease))
        assert status == 200 and envelope["raw_words"] == [0]
        # Exact register rule/value safeguards are unchanged.
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-bad-value", nonce="n-bad-value",
                             words=[2], ownership=manual_lease))
        assert status == 403 and envelope["error_category"] == "value_not_allowed"
        assert _fc16_requests(serial) == []
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-manual", nonce="n-manual",
                             words=[3], ownership=manual_lease))
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["physical_transmission"] is True
        assert envelope["readback_raw_words"] == [3]
        assert len(_fc16_requests(serial)) == 1

        # Normal FC03 Viewer/local acquisition reads remain independent of the
        # command ownership lease and are not blocked by it.
        status, envelope = _http(
            port, "POST", READ_ENDPOINT, token="read-token",
            body={"protocol": PROTOCOL_VERSION, "request_id": "normal-read-1",
                  "channel": "inverter_1", "slave_id": 1,
                  "register_address": 0x0404, "quantity": 1})
        assert status == 200 and envelope["request_status"] == "success"
        assert envelope["raw_words"] == [2]

        # Lease expiry rejects stale ownership fail-closed; a new owner can
        # acquire only after expiry.
        clock.advance(31.0)
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token="write-token",
            body=_readback_body(request_id="rb-expired",
                                ownership=manual_lease))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_expired"
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-expired", nonce="n-expired",
                             ownership=manual_lease))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_expired"
        assert len(_fc16_requests(serial)) == 1

        status, envelope = _acquire(port, mode="autonomous_control",
                                    owner_id="controller",
                                    token="autonomous-token")
        assert status == 200
        autonomous_lease = _lease_ref(envelope)
        assert autonomous_lease["mode"] == "autonomous_control"
        status, envelope = _http(
            port, "POST", READ_ENDPOINT, token="read-token",
            body={"protocol": PROTOCOL_VERSION, "request_id": "normal-read-2",
                  "channel": "inverter_1", "slave_id": 1,
                  "register_address": 0x0404, "quantity": 1})
        assert status == 200 and envelope["raw_words"] == [2]
        # Competing manual command lease fails while autonomous owns channel.
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-competing-manual",
                             nonce="n-competing-manual", words=[0],
                             ownership=manual_lease))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_expired"
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="autonomous-token",
            body=_write_body(request_id="w-autonomous", nonce="n-autonomous",
                             words=[0], ownership=autonomous_lease))
        assert status == 200 and envelope["readback_raw_words"] == [0]
        assert len(_fc16_requests(serial)) == 2

        # Release revokes old ownership; wrong owner cannot release.
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
            token="autonomous-token",
            body={**_identity(), "request_id": "rel-wrong",
                  "lease_id": autonomous_lease["lease_id"],
                  "owner_id": "wrong", "mode": "autonomous_control"})
        assert status == 403
        assert envelope["error_category"] == "command_ownership_mismatch"
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
            token="autonomous-token",
            body={**_identity(), "request_id": "rel-1",
                  "lease_id": autonomous_lease["lease_id"],
                  "owner_id": "controller", "mode": "autonomous_control"})
        assert status == 200 and envelope["ownership"]["released"] is True
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token="autonomous-token",
            body=_readback_body(request_id="rb-released",
                                ownership=autonomous_lease))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_revoked"

        # Explicit operator revoke also invalidates an active lease.
        status, envelope = _acquire(port, mode="manual_control",
                                    owner_id="m3")
        assert status == 200
        lease3 = _lease_ref(envelope)
        status, envelope = _http(
            port, "POST", COMMAND_OWNERSHIP_REVOKE_ENDPOINT,
            token="write-token",
            body={**_identity(), "request_id": "rev-1",
                  "lease_id": lease3["lease_id"],
                  "reason": "operator revoke test"})
        assert status == 200 and envelope["ownership"]["revoked"] is True
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-revoked", nonce="n-revoked",
                             words=[3], ownership=lease3))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_revoked"
        # Unknown lease identity with no active lease is rejected as missing.
        status, envelope = _http(
            port, "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(
                request_id="w-missing-lease", nonce="n-missing-lease",
                words=[3], ownership={
                    "lease_id": "never-issued", "owner_id": "nobody",
                    "mode": "manual_control"}))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_missing"
        assert len(_fc16_requests(serial)) == 2

        # Status endpoint requires command token and reports active/tombstones.
        status, envelope = _http(
            port, "GET", COMMAND_OWNERSHIP_STATUS_ENDPOINT,
            token="write-token")
        assert status == 200
        assert envelope["ownership"]["ownership_enforced"] is True
        assert envelope["ownership"]["normal_reads_require_ownership"] is False
        assert envelope["ownership"]["active_leases"] == []
        status, _ = _http(port, "GET", COMMAND_OWNERSHIP_STATUS_ENDPOINT,
                          token="read-token")
        assert status == 401


def test_gateway_validates_ownership_immediately_before_serial_dispatch(
        tmp_path):
    clock = StoreClock()
    store = CommandOwnershipStore(clock=clock)
    serial = CommandSerial(mode_value=0)

    def expiring_factory(**_kwargs):
        # Transport creation happens inside the channel lock before the final
        # ownership validation; simulate lease expiry in that window.
        clock.advance(60.0)
        return serial

    (tmp_path / "write").mkdir()
    with _running_command_gateway(
            tmp_path / "write", serial=serial, store=store,
            serial_factory=expiring_factory) as gateway:
        status, envelope = _acquire(gateway["port"], ttl_s=30.0)
        assert status == 200
        lease = _lease_ref(envelope)
        # HTTP precheck sees active lease; channel revalidates immediately
        # before FC16 write and rejects expired lease with zero transmission.
        status, envelope = _http(
            gateway["port"], "POST", WRITE_ENDPOINT, token="write-token",
            body=_write_body(request_id="w-expire-race",
                             nonce="n-expire-race", words=[3],
                             ownership=lease))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_expired"
        assert envelope["physical_transmission"] is False
        assert envelope["write_acknowledged"] is False
        assert _fc16_requests(serial) == []
        assert serial.requests == []
        status = store.status()
        assert status["statistics"]["leases_expired"] >= 1
        assert status["active_leases"] == []

    # The same immediate-dispatch boundary check applies to command readback.
    clock2 = StoreClock()
    store2 = CommandOwnershipStore(clock=clock2)
    serial2 = CommandSerial(mode_value=0)

    def expiring_factory2(**_kwargs):
        clock2.advance(60.0)
        return serial2

    (tmp_path / "readback").mkdir()
    with _running_command_gateway(
            tmp_path / "readback", serial=serial2, store=store2,
            serial_factory=expiring_factory2) as gateway:
        status, envelope = _acquire(gateway["port"], ttl_s=30.0)
        assert status == 200
        lease = _lease_ref(envelope)
        status, envelope = _http(
            gateway["port"], "POST", READBACK_ENDPOINT, token="write-token",
            body=_readback_body(request_id="rb-expire-race",
                                ownership=lease))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_expired"
        assert envelope["physical_transmission"] is False
        assert serial2.requests == []


def test_manual_physical_client_acquires_releases_and_respects_competing_owner(
        tmp_path):
    serial = CommandSerial(mode_value=0)
    with _running_command_gateway(
            tmp_path, serial=serial, rules=_mode_and_schedule_rules(),
            autonomous_token="autonomous-token") as gateway:
        port = gateway["port"]
        token_file = gateway["command_token"]
        client = PhysicalCommandClient(
            address="127.0.0.1", port=port, gateway_channel="inverter_1",
            slave_id=1, device_id="inverter_home", firmware="V120005",
            protocol_version="01.36", token_file=str(token_file),
            register_address=0x1110, allowed_values=(0, 3))
        # Legacy direct use without a lease fails closed before any HTTP write.
        with pytest.raises(PhysicalCommandError, match="ownership lease is required"):
            client.readback(register_address=0x1110, register_width=1)
        assert _fc16_requests(serial) == []

        acquired = client.acquire_ownership(
            owner_id="viewer-manual-1", mode="manual_control", ttl_s=60.0,
            reason="manual compatibility test")
        assert acquired["ownership"]["mode"] == "manual_control"
        assert client.ownership["lease_id"] == \
            acquired["ownership"]["lease_id"]
        assert client.readback(register_address=0x1110,
                               register_width=1)["raw_words"] == [0]
        written = client.write_words(
            [3], register_address=0x1110, register_width=1,
            request_id="manual-write-1", nonce="manual-nonce-1")
        assert written["physical_transmission"] is True
        assert written["readback_raw_words"] == [3]
        assert serial.registers[0x1110] == 3

        # A competing autonomous client cannot acquire the channel until the
        # manual lease is released, and cannot reuse the manual lease id.
        competing = PhysicalCommandClient(
            address="127.0.0.1", port=port, gateway_channel="inverter_1",
            slave_id=1, device_id="inverter_home", firmware="V120005",
            protocol_version="01.36",
            token_file=str(gateway["autonomous_token"]),
            register_address=0x1110, allowed_values=(0, 3))
        with pytest.raises(PhysicalCommandTransportError) as exc_info:
            competing.acquire_ownership(
                owner_id="ems-autonomous-1", mode="autonomous_control",
                ttl_s=60.0)
        assert exc_info.value.category == "command_ownership_conflict"
        with pytest.raises(PhysicalCommandTransportError) as exc_info:
            competing._post(
                WRITE_ENDPOINT,
                _write_body(request_id="competing-manual-lease",
                            nonce="competing-manual-nonce", words=[0],
                            ownership={
                                "lease_id": client.ownership["lease_id"],
                                "owner_id": "ems-autonomous-1",
                                "mode": "autonomous_control"}))
        assert exc_info.value.category == "command_ownership_mismatch"
        assert len(_fc16_requests(serial)) == 1

        # Renew preserves the lease id; release revokes it.
        renewed = client.renew_ownership(ttl_s=60.0)
        assert renewed["ownership"]["lease_id"] == \
            acquired["ownership"]["lease_id"]
        client.release_ownership(reason="manual complete")
        assert client.ownership is None
        status, envelope = _http(
            port, "POST", READBACK_ENDPOINT, token="write-token",
            body=_readback_body(request_id="rb-after-release",
                                ownership=_lease_ref(acquired)))
        assert status == 403
        assert envelope["error_category"] == "command_ownership_revoked"

        acquired2 = competing.acquire_ownership(
            owner_id="ems-autonomous-1", mode="autonomous_control",
            ttl_s=60.0)
        assert acquired2["ownership"]["mode"] == "autonomous_control"
        assert competing.write_words(
            [0], register_address=0x1110, register_width=1,
            request_id="auto-write-1",
            nonce="auto-nonce-1")["readback_raw_words"] == [0]
        competing.release_ownership()


def test_autonomous_ownership_does_not_interrupt_local_acquisition_or_snapshot(
        tmp_path):
    clock = SharedFakeClock()
    owner, _ = _owner(tmp_path, clock=clock)
    try:
        first = owner.run_cycle()
        assert first["communication_outcome"] == "success"
        calls_after_first = len(owner.transport.calls)
        handover = owner.acquire_control_ownership(
            AUTONOMOUS_CONTROL, "ems-autonomous:inverter_home:1",
            ttl_s=30.0, reason="autonomous command ownership")
        assert handover["handover"]["local_acquisition_yielded"] is False
        assert handover["handover"]["local_acquisition_continues"] is True
        assert owner.ownership.allows_local_acquisition(
            owner.config.owner_id) is True
        clock.advance(1.0)
        continued = owner.run_cycle()
        assert continued["paused_for_ownership"] is False
        assert continued["communication_outcome"] == "success"
        assert len(owner.transport.calls) > calls_after_first
        snapshot = owner.snapshot()
        assert snapshot["ownership"]["lease"]["mode"] == AUTONOMOUS_CONTROL
        assert snapshot["ownership"]["local_acquisition_allowed"] is True
        assert snapshot["blocks"]
        # Releasing autonomous ownership returns the lease to local acquisition.
        owner.release_control_ownership("ems-autonomous:inverter_home:1",
                                        AUTONOMOUS_CONTROL)
        clock.advance(1.0)
        resumed = owner.run_cycle()
        assert resumed["paused_for_ownership"] is False
        assert resumed["ownership"]["lease"]["mode"] == "local_acquisition"
    finally:
        owner.close()


def test_autonomous_gateway_writer_uses_gateway_lease_end_to_end(tmp_path):
    controller, _, _, _ = _controller(tmp_path / "controlled")
    config = controller.config
    serial = CommandSerial(mode_value=0)
    gateway_root = tmp_path / "gateway"
    gateway_root.mkdir()
    try:
        with _running_command_gateway(
                gateway_root, serial=serial,
                rules=_mode_and_schedule_rules(),
                command_token="write-token",
                autonomous_token="autonomous-write-token") as gateway:
            config = replace(
                config,
                gateway=replace(config.gateway, port=gateway["port"]))
            authorization = load_autonomous_authorization(config)
            writer = AutonomousGatewayWriteClient(config, authorization)
            # No membership in gateway ownership -> client fails closed locally
            # and transmits nothing.
            missing = writer.write_words(
                0x1110, [3], request_id="real-auto-missing",
                nonce="real-auto-missing-nonce")
            assert missing["request_status"] == "failure"
            assert missing["error_category"] == "command_ownership_required"
            assert _fc16_requests(serial) == []
            acquired = writer.acquire_command_ownership(
                "ems-autonomous:inverter_home:test", ttl_s=60.0,
                reason="real gateway ownership test")
            assert acquired["ownership"]["mode"] == "autonomous_control"
            assert acquired["ownership"]["channel"] == "inverter_1"
            written = writer.write_words(
                0x1110, [3], request_id="real-auto-write",
                nonce="real-auto-nonce")
            assert written["request_status"] == "success", written
            assert written["physical_transmission"] is True
            assert written["readback_raw_words"] == [3]
            assert serial.registers[0x1110] == 3
            assert len(_fc16_requests(serial)) == 1
            renewed = writer.renew_command_ownership(
                "ems-autonomous:inverter_home:test", ttl_s=60.0,
                reason="renew")
            assert renewed["ownership"]["lease_id"] == \
                acquired["ownership"]["lease_id"]
            writer.release_command_ownership(reason="complete")
            assert writer.ownership is None
            assert gateway["store"].status()["active_leases"] == []
    finally:
        controller.close()


def test_manual_control_ownership_helpers_acquire_and_release_gateway_lease(
        tmp_path):
    manager = InteractiveControlManager(type("Runtime", (), {
        "queries": type("Queries", (), {
            "path": str(tmp_path / "history.sqlite")})(),
    })())
    events = []

    class Client:
        def acquire_ownership(self, *, owner_id, mode, ttl_s, reason=None):
            events.append(("acquire", owner_id, mode, ttl_s, reason))
            return {"ownership": {"lease_id": "manual-lease-1",
                                  "owner_id": owner_id, "mode": mode}}

        def release_ownership(self, *, reason=None):
            events.append(("release", reason))
            return {"ownership": {"released": True}}

    client = Client()
    device = SimpleNamespace(id="inverter_home")
    session = {"session_id": "manual-session-1"}
    ownership = manager._acquire_gateway_command_ownership(
        client, device, session, "manual apply")
    assert ownership["mode"] == "manual_control"
    assert ownership["owner_id"].startswith(
        "viewer-manual-control-gateway:manual-session-1:")
    manager._release_gateway_command_ownership(ownership)
    assert events[0][0] == "acquire"
    assert events[0][2] == "manual_control"
    assert events[0][3] == 120.0
    assert events[1][0] == "release"

    # A handover failure surfaces as a typed PhysicalCommandError so Inverter
    # Control refuses before pre-write readback/write.
    class FailingClient:
        def acquire_ownership(self, **_kwargs):
            raise PhysicalCommandTransportError(
                "gateway lease owned by autonomous controller",
                category="command_ownership_conflict")

    with pytest.raises(PhysicalCommandError, match="ownership handover failed"):
        manager._acquire_gateway_command_ownership(
            FailingClient(), device, session, "manual apply")


class OwnedFakeGateway(FakeAutonomousGateway):
    """Fake gateway writer enforcing the gateway command ownership contract."""

    def __init__(self):
        super().__init__()
        self._active_lease = None
        self.ownership_acquires = []
        self.ownership_releases = []
        self.ownership_renewals = []

    def inject_active_lease(self, lease):
        self._active_lease = dict(lease) if lease is not None else None

    def _lease_dict(self, owner_id, ttl_s):
        return {
            "lease_id": self._active_lease["lease_id"],
            "channel": "inverter_1", "slave_id": 1,
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36", "mode": "autonomous_control",
            "owner_id": owner_id, "ttl_s": ttl_s,
            "acquired_at": "2026-12-24T12:00:00+00:00",
            "renewed_at": "2026-12-24T12:00:00+00:00", "remaining_s": ttl_s,
            "active": True,
        }

    def acquire_command_ownership(self, owner_id, *, ttl_s, reason=None):
        self.ownership_acquires.append((owner_id, ttl_s, reason))
        if self._active_lease is not None and (
                self._active_lease.get("owner_id") != owner_id or
                self._active_lease.get("mode") != "autonomous_control"):
            raise CommandOwnershipClientError(
                "channel command ownership already held",
                category="command_ownership_conflict")
        if self._active_lease is None:
            self._active_lease = {
                "lease_id": f"lease-{len(self.ownership_acquires)}",
                "owner_id": owner_id, "mode": "autonomous_control",
            }
            renewed = False
        else:
            renewed = True
        return {"request_status": "success",
                "ownership": self._lease_dict(owner_id, ttl_s),
                "renewed": renewed}

    def renew_command_ownership(self, owner_id, *, ttl_s, reason=None):
        self.ownership_renewals.append((owner_id, ttl_s, reason))
        return self.acquire_command_ownership(
            owner_id, ttl_s=ttl_s, reason=reason)

    def release_command_ownership(self, *, reason=None):
        if self._active_lease is None:
            return None
        self.ownership_releases.append((self._active_lease.get("owner_id"),
                                        reason))
        self._active_lease = None
        return {"request_status": "success",
                "ownership": {"released": True}}

    def write_words(self, register_address, words, *, request_id=None,
                    nonce=None):
        if self._active_lease is None:
            return {"request_status": "failure",
                    "error_category": "command_ownership_missing",
                    "error_message": "no active command ownership lease",
                    "physical_transmission": False,
                    "outcome_unknown": False, "write_acknowledged": False,
                    "request_id": request_id}
        return super().write_words(register_address, words,
                                   request_id=request_id, nonce=nonce)


def test_crash_and_ownership_conflict_preserve_autonomous_restoration_obligation(
        tmp_path):
    gateway = OwnedFakeGateway()
    ownership = FakeOwnership()
    controller1, gateway, ownership, clock = _controller(
        tmp_path / "ownership-crash", gateway=gateway,
        ownership=ownership)
    state_dir = tmp_path / "ownership-crash" / "state"
    execution_path = state_dir / "execution.json"
    try:
        assert controller1.start_ems()["request_status"] == "success"
        digest = json.loads(
            (state_dir / "original-snapshot.json").read_text()
        )["capture_sha256"]
        original_lease = dict(gateway._active_lease)
        assert original_lease["mode"] == "autonomous_control"
        assert gateway.ownership_acquires[0][0].startswith(
            "ems-autonomous:inverter_home:")
        crash_execution_state = execution_path.read_text()
        # Simulate controlled shutdown/release, then restore the persisted
        # active state + lingering gateway lease to represent an unclean crash.
        controller1.close()
        execution_path.write_text(crash_execution_state)
        gateway.inject_active_lease(original_lease)
    finally:
        if not controller1.execution._closed:
            controller1.close()

    # Restarted controller sees persisted active state -> RECOVERING, retains
    # the immutable original obligation, and fails closed while the old gateway
    # lease is still owned by the prior generation.
    writes_before = len(gateway.write_attempts)
    config = controller1.config
    controller2 = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(), clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        status = controller2.execution_status()
        assert status["state"] == "recovering"
        assert status["original_snapshot"]["digest"] == digest
        assert status["restoration_required"] is True
        recovered = controller2.execution.recover_on_start()
        assert recovered["state"] == "fault"
        assert recovered["reason"] == "recovery_ownership_handover_failed"
        assert len(gateway.write_attempts) == writes_before
        assert json.loads(
            (state_dir / "original-snapshot.json").read_text()
        )["capture_sha256"] == digest
        assert gateway._active_lease == original_lease

        # Once the stale gateway lease is revoked/expired, explicit restoration
        # reacquires ownership and completes ordered verification; the original
        # obligation was never lost or overwritten.
        gateway.inject_active_lease(None)
        restored = controller2.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored["restored_verified"] is True
        restore_writes = gateway.write_attempts[writes_before:]
        assert [register for register, _ in restore_writes] == [0x1187, 0x1110]
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert json.loads(
            (state_dir / "original-snapshot.json").read_text()
        )["capture_sha256"] == digest
        assert controller2.execution_status()["restoration_required"] is False
        assert gateway._active_lease is None
    finally:
        controller2.close()


def test_interrupted_recovery_handover_preserves_manual_obligation_and_retries_explicitly(
        tmp_path, monkeypatch):
    capture = _capture(tmp_path)
    auth_path = _authorization(tmp_path, capture)
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(
        device_id="inverter_home", firmware="V120005", operator="owner",
        started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute(
        "UPDATE control_sessions SET session_id=? WHERE session_id=?",
        (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    registers = {0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209], 0x1110: [3]}
    actions = []
    acquired = []
    released = []
    fail_first_acquire = {"value": True}

    class Client:
        def __init__(self, **_kwargs):
            self.active = False

        def acquire_ownership(self, *, owner_id, mode, ttl_s, reason=None):
            acquired.append((owner_id, mode, ttl_s, reason))
            if fail_first_acquire["value"]:
                fail_first_acquire["value"] = False
                raise PhysicalCommandTransportError(
                    "stale gateway command lease owns channel",
                    category="command_ownership_conflict")
            self.active = True
            return {"ownership": {"lease_id": "recovery-lease-1",
                                  "owner_id": owner_id, "mode": mode}}

        def release_ownership(self, *, reason=None):
            assert self.active is True
            released.append(reason)
            self.active = False
            return {"ownership": {"released": True}}

        def readback(self, *, register_address, register_width):
            assert self.active is True
            assert len(registers[register_address]) == register_width
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert self.active is True
            assert actions[-1] == "pause"
            registers[register_address] = list(words)
            return {"readback_raw_words": list(words),
                    "readback_match": True,
                    "request_id": "synthetic-recovery-request"}

    acquisition = {"requested": True, "actual": "online"}

    def api_with_gate(base, method, path, body=None):
        if path.endswith("/control"):
            return {
                "session": {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256":
                        capture["snapshot_integrity_sha256"],
                    "original_values": capture["original_values"],
                },
                "physical_write_authorized": False,
            }
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(
                    requested=body["action"] == "resume",
                    actual=("online" if body["action"] == "resume"
                            else "paused"))
                actions.append(body["action"])
            return {**acquisition, "in_flight": 0}
        return {"requested": True, "actual": "online", "in_flight": 0}

    monkeypatch.setattr(recovery, "_api", api_with_gate)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    journal = tmp_path / "attempt.json"
    # First explicit recovery is interrupted at ownership handover: no reads,
    # writes, audit mutation or obligation loss; the authorization remains.
    with pytest.raises(recovery.RecoveryRefused,
                       match="Gateway command ownership handover failed"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788",
            authorization_path=auth_path, audit_path=audit,
            journal_path=journal,
            preflight_check=lambda *_: None)
    assert acquired and acquired[0][1] == "manual_control"
    assert released == []
    assert registers == {0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
                         0x1110: [3]}
    assert actions == []
    assert auth_path.exists()
    snapshot = recovery.load_capture(tmp_path / "captured.json")
    assert snapshot["snapshot_integrity_sha256"] == \
        capture["snapshot_integrity_sha256"]

    # Explicit retry after ownership conflict clears acquires, reads, writes,
    # verifies and releases the gateway lease; original obligation restored.
    checked = []
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788",
        authorization_path=auth_path, audit_path=audit,
        journal_path=tmp_path / "attempt-2.json",
        preflight_check=lambda address, *_: checked.append(address))
    assert checked == [0x1187, 0x1110]
    assert actions == ["pause", "resume", "pause", "resume"]
    assert registers == {0x1187: [0] * 6, 0x1110: [0]}
    assert len(acquired) == 2
    assert len(released) == 1
    assert not auth_path.exists()
    audit_store = ControlAuditStore(audit)
    try:
        assert audit_store.verify_physical_chain(capture["audit_session_id"])
    finally:
        audit_store.close()


def test_gateway_post_write_diagnostics_exception_is_outcome_unknown(
        tmp_path, monkeypatch):
    from ari_sofar.gateway.channels import GatewayChannel
    from ari_sofar.gateway.config import (
        GatewayAllowInterval, GatewayChannelConfig, GatewayCommandRule,
    )

    serial_path = tmp_path / "synthetic-serial"
    serial_path.write_text("")
    config = GatewayChannelConfig(
        id="inverter_1", serial_path=str(serial_path),
        slave_ids=(1,),
        allowlist=(GatewayAllowInterval(1, 0x1110, 1),))
    rule = GatewayCommandRule(register_address=0x1110, width=1,
                              function_code=16, allowed_values=(0, 3))

    class Transport:
        fail_diagnostics = True

        def write_multiple_registers(self, address, words):
            return {"raw_request_hex": "AA", "raw_response_hex": "BB"}

        def diagnostics(self):
            if self.fail_diagnostics:
                raise RuntimeError("synthetic diagnostics failure")
            return {}

        def read_holding_registers(self, address, quantity):
            return [3]

        def disconnect(self):
            pass

    channel = GatewayChannel(config, write_rule=rule)
    channel._transport = Transport()
    result = channel.execute_command_write(
        slave_id=1, register_address=0x1110, function_code=16,
        words=[3], readback_address=0x1110, readback_quantity=1,
        ownership_validator=lambda: None)
    assert result["request_status"] == "failure"
    assert result["physical_transmission"] is True
    assert result["serial_transmission"] is True
    assert result["write_acknowledged"] is True
    assert result["outcome_unknown"] is True
    assert result["outcome"] == "readback_failed"
