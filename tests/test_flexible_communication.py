"""Flexible inverter/interface configuration, selection and identity tests."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.acquisition import acquire_cycle, run_worker
from ari_sofar.acquisition_control import AcquisitionControl
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import (NO_ACTIVE_INTERFACE, Settings,
                               active_communication_interface,
                               configured_interfaces, device_has_active_interface,
                               get_device, load_settings)
from ari_sofar.identity import (IDENTITY_REVIEWED_BLOCKS,
                                stored_inverter_serial,
                                verify_inverter_identity)
from ari_sofar.metadata_discovery import REVIEWED_ADDRESSES
from ari_sofar.storage import Store
from ari_sofar.transport.channel import device_channel_key
from ari_sofar.transport.errors import (TransportTimeoutError)
from ari_sofar.transport.factory import build_transport, supported_transport_ids
from ari_sofar.web.application import create_app
from ari_sofar.web.ownership import ServiceOwnership
from ari_sofar.web.queries import EvidenceQueries

from test_modbus_rtu_integration import BASE_CATALOGUE, WORDS, SimpleWordTransport

ROOT = Path(__file__).parents[1]
CATALOGUE_PATH = str(ROOT / "registers/sofar_hyd_g3.toml")


def ascii_words(text: str, count: int = 7) -> list[int]:
    raw = text.encode("ascii")
    raw = raw + b"\x00" * (count * 2 - len(raw))
    raw = raw[:count * 2]
    return [int.from_bytes(raw[index:index + 2], "big")
            for index in range(0, len(raw), 2)]


def _token_file(tmp_path: Path, name: str = "gateway.token") -> Path:
    path = tmp_path / name
    path.write_text("test-gateway-token")
    path.chmod(0o600)
    return path


def _write_config(tmp_path: Path, devices: list[str]) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        f'database = "{tmp_path / "evidence.sqlite"}"\n'
        f'catalogue = "{CATALOGUE_PATH}"\n\n' + "\n\n".join(devices) + "\n")
    return path


def _interface(interface_id, name, transport, **fields):
    lines = ["[[devices.interfaces]]",
             f'id = "{interface_id}"', f'name = "{name}"',
             f'transport = "{transport}"']
    for key, value in fields.items():
        if value is None:
            continue
        rendered = (f'"{value}"' if isinstance(value, str)
                    else str(value).lower() if isinstance(value, bool)
                    else str(value))
        lines.append(f"{key} = {rendered}")
    return "\n".join(lines)


def _device(device_id="inverter_1", *, interfaces=None, active="local_rtu",
            enabled=True, **fields):
    lines = ["[[devices]]", f'id = "{device_id}"', f'name = "{device_id}"',
             'catalogue = "sofar_hyd_g3"', "poll_interval = 1.0",
             f"enabled = {str(enabled).lower()}"]
    if active is not None:
        lines.append(f'active_interface = "{active}"')
    for key, value in fields.items():
        rendered = (f'"{value}"' if isinstance(value, str)
                    else str(value).lower() if isinstance(value, bool)
                    else str(value))
        lines.append(f"{key} = {rendered}")
    if interfaces:
        lines.append("")
        lines.append("\n\n".join(interfaces))
    return "\n".join(lines)


def test_identity_reviewed_blocks_match_existing_reviewed_definitions():
    reviewed = {}
    for name, address, count, _data_type in IDENTITY_REVIEWED_BLOCKS:
        assert REVIEWED_ADDRESSES[name] == (address, count)


def test_new_and_mixed_interface_config_configurations_load_statically(tmp_path):
    token = _token_file(tmp_path)
    local = _interface("local_rtu", "Local RS485", "modbus_rtu",
                       address="/dev/serial/by-id/local-absent", slave_id=1,
                       serial_baud=9600, serial_min_gap_ms=20.0)
    remote = _interface("remote_rs485", "Remote RS485", "remote_rtu",
                        address="gateway.invalid", port=8443,
                        gateway_channel="inverter_1", slave_id=1,
                        token_file=str(token), network_timeout_s=4.0)
    logger = _interface("logger", "SOLARMAN", "solarman_v5",
                        address="logger.invalid", port=8899,
                        logger_serial=123, slave_id=1)
    config = _write_config(tmp_path, [
        _device("solarman_only", interfaces=[logger], active="logger"),
        _device("local_only", interfaces=[local], active="local_rtu"),
        _device("remote_only", interfaces=[remote], active="remote_rs485"),
        _device("both_local", interfaces=[
            _interface("logger", "SOLARMAN", "solarman_v5",
                       address="logger2.invalid", logger_serial=124),
            _interface("local_rtu", "Local RS485", "modbus_rtu",
                       address="/dev/serial/by-id/local2-absent")],
            active="local_rtu"),
        _device("both_remote", interfaces=[
            _interface("logger", "SOLARMAN", "solarman_v5",
                       address="logger3.invalid", logger_serial=125),
            _interface("remote_rs485", "Remote RS485", "remote_rtu",
                       address="gateway3.invalid", port=8443,
                       gateway_channel="inverter_3", token_file=str(token))],
            active="remote_rs485"),
    ])
    settings = load_settings(config)
    assert not settings.invalid_devices
    assert len(settings.devices) == 5
    by_id = {device.id: device for device in settings.devices}
    assert by_id["solarman_only"].transport == "solarman_v5"
    assert by_id["local_only"].transport == "modbus_rtu"
    assert by_id["remote_only"].transport == "remote_rtu"
    assert by_id["remote_only"].gateway_channel == "inverter_1"
    assert by_id["both_remote"].active_interface == "remote_rs485"
    assert len(configured_interfaces(by_id["both_remote"])) == 2
    assert active_communication_interface(by_id["both_local"]).id == "local_rtu"
    # Inactive interface has not been opened/owned; only active key exists.
    assert device_channel_key(by_id["both_local"])[0] == "modbus_rtu"
    assert by_id["remote_only"].token_file == str(token)


def test_legacy_configuration_loads_unchanged_with_synthesized_interface():
    settings = load_settings(ROOT / "config.example.toml")
    assert not settings.invalid_devices
    device = get_device(settings, "inverter_lab")
    assert device.interfaces == ()
    interfaces = configured_interfaces(device)
    assert len(interfaces) == 1 and interfaces[0].id == "legacy"
    assert interfaces[0].transport == "solarman_v5"
    assert device_has_active_interface(device)
    assert device.id == "inverter_lab"


def test_explicit_no_active_interface_is_valid_and_never_polls(tmp_path):
    local = _interface("local_rtu", "Local RS485", "modbus_rtu",
                       address="/dev/serial/by-id/not-present")
    config = _write_config(tmp_path, [
        _device("inactive", interfaces=[local], active="none")])
    settings = load_settings(config)
    assert not settings.invalid_devices
    device = settings.devices[0]
    assert device.active_interface == NO_ACTIVE_INTERFACE
    assert active_communication_interface(device) is None
    assert not device_has_active_interface(device)
    store = Store(tmp_path / "no-active.sqlite")
    calls = []
    try:
        assert run_worker(device, lambda _d: calls.append("built"),
                          BASE_CATALOGUE, store, cycles=2) == 0
        assert calls == []
        assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 0
    finally:
        store.close()


def test_disabled_inverter_with_unavailable_interfaces_needs_no_hardware(tmp_path):
    token = _token_file(tmp_path)
    local = _interface("local", "Local", "modbus_rtu",
                       address="/dev/does-not-exist-rtu", enabled=False)
    remote = _interface("remote", "Remote", "remote_rtu",
                        address="unreachable.invalid", gateway_channel="ch",
                        token_file=str(token), enabled=False)
    config = _write_config(tmp_path, [
        _device("disabled", interfaces=[local, remote], active="none",
                enabled=False)])
    settings = load_settings(config)
    assert not settings.invalid_devices
    assert settings.devices[0].enabled is False


@pytest.mark.parametrize("overrides,phrase", [
    ({"active": "missing"}, "not configured"),
    ({"active": "disabled_iface"}, "disabled"),
    ({"ambiguous": True}, "Ambiguous"),
])
def test_invalid_interface_selection_and_ambiguity_rejected(
        tmp_path, overrides, phrase):
    local = _interface("local", "Local", "modbus_rtu",
                       address="/dev/serial/by-id/x", enabled=True)
    active = overrides.get("active", "local")
    extra = {}
    if overrides.get("ambiguous"):
        extra = {"transport": "solarman_v5", "address": "192.0.2.1"}
    if active == "disabled_iface":
        local = _interface("disabled_iface", "Disabled", "modbus_rtu",
                           address="/dev/serial/by-id/x", enabled=False)
        active = "disabled_iface"
    config = _write_config(tmp_path, [
        _device("bad", interfaces=[local], active=active, **extra)])
    settings = load_settings(config)
    assert settings.devices == ()
    assert phrase in settings.invalid_devices[0][1]


def test_duplicate_interface_ids_and_conflicting_endpoints_rejected(tmp_path):
    a = _interface("same", "A", "modbus_rtu", address="/dev/serial/by-id/a")
    b = _interface("same", "B", "modbus_rtu", address="/dev/serial/by-id/b")
    settings = load_settings(_write_config(tmp_path, [
        _device("dup_ids", interfaces=[a, b], active="same")]))
    assert settings.devices == ()
    assert "interface IDs must be unique" in settings.invalid_devices[0][1]

    real = tmp_path / "ttyUSB9"
    real.write_text("marker")
    alias = tmp_path / "by-id-alias"
    alias.symlink_to(real)
    first = _interface("rtu", "RTU", "modbus_rtu", address=str(real))
    second = _interface("rtu", "RTU", "modbus_rtu", address=str(alias))
    settings = load_settings(_write_config(tmp_path, [
        _device("a", interfaces=[first], active="rtu"),
        _device("b", interfaces=[second], active="rtu")]))
    assert settings.devices == ()
    assert len(settings.invalid_devices) == 2
    assert all("Duplicate physical communication channel" in reason
               for _, reason in settings.invalid_devices)


@pytest.mark.parametrize("transport,fields,phrase", [
    ("solarman_v5", {"address": "host", "serial_baud": 9600}, "unsupported field"),
    ("modbus_rtu", {"address": "/dev/serial/by-id/x", "logger_serial": 5},
     "unsupported field"),
    ("remote_rtu", {"address": "gateway.invalid", "gateway_channel": "ch",
                    "use_tls": False}, "Plaintext HTTP"),
    ("remote_rtu", {"address": "gateway.invalid", "gateway_channel": "ch"},
     "token_file is required"),
])
def test_transport_specific_validation_rejects_irrelevant_or_conflicting_fields(
        tmp_path, transport, fields, phrase):
    if "token_file" not in fields and transport == "remote_rtu" and \
            "token_file is required" not in phrase:
        fields = {**fields, "token_file": str(_token_file(tmp_path))}
    iface = _interface("iface", "Iface", transport, **fields)
    config = _write_config(tmp_path, [
        _device("bad", interfaces=[iface], active="iface")])
    settings = load_settings(config)
    assert settings.devices == ()
    assert phrase in settings.invalid_devices[0][1]


def test_inactive_alternative_is_not_polled_or_owned(tmp_path):
    local = _interface("inactive_rtu", "Unavailable inactive RS485", "modbus_rtu",
                       address="/dev/serial/by-id/not-present")
    logger = _interface("logger", "SOLARMAN", "solarman_v5",
                        address="192.0.2.10", logger_serial=7)
    config = _write_config(tmp_path, [
        _device("mixed", interfaces=[logger, local], active="logger")])
    settings = load_settings(config)
    device = settings.devices[0]
    assert device.transport == "solarman_v5"
    assert device_channel_key(device) == ("192.0.2.10", 8899, 7)
    # Only the active channel is owned; inactive RTU path is not touched.
    with ServiceOwnership([device]):
        pass
    calls = []
    store = Store(tmp_path / "inactive.sqlite")
    try:
        transport = SimpleWordTransport(dict(WORDS))
        assert run_worker(device, lambda d: calls.append(d.transport) or transport,
                          BASE_CATALOGUE, store, cycles=1) == 1
        assert calls == ["solarman_v5"]
        assert store.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
    finally:
        store.close()


def test_historical_continuity_following_configuration_interface_change(tmp_path):
    database = tmp_path / "history.sqlite"
    store = Store(database)
    token = _token_file(tmp_path)
    solarman_device = replace(
        get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab"),
        id="inverter_1", name="Inverter 1", enabled=True,
        address="192.0.2.10", transport="solarman_v5", logger_serial=7,
        catalogue="sofar_hyd_g3")
    try:
        acquire_cycle(solarman_device, SimpleWordTransport(dict(WORDS)),
                      BASE_CATALOGUE, store)
    finally:
        store.close()
    remote = _interface("remote", "Remote RS485", "remote_rtu",
                        address="gateway.invalid", gateway_channel="inverter_1",
                        token_file=str(token))
    local = _interface("local", "Local RS485", "modbus_rtu",
                       address="/dev/serial/by-id/x")
    config = _write_config(tmp_path, [
        _device("inverter_1", interfaces=[local, remote], active="remote")])
    settings = load_settings(config)
    assert not settings.invalid_devices
    remote_device = settings.devices[0]
    assert remote_device.id == "inverter_1"
    assert remote_device.transport == "remote_rtu"
    assert remote_device.interfaces[1].transport == "remote_rtu"
    store = Store(database)
    try:
        acquire_cycle(remote_device, SimpleWordTransport(dict(WORDS)),
                      BASE_CATALOGUE, store)
        assert store.db.execute(
            "SELECT COUNT(*) FROM cycles WHERE device_id='inverter_1'"
        ).fetchone()[0] == 2
        assert store.db.execute(
            "SELECT DISTINCT device_id FROM measurements").fetchall() == [
                ("inverter_1",)]
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] > 0
        blocks = store.db.execute(
            "SELECT name, raw_words_json FROM blocks WHERE device_id='inverter_1' "
            "ORDER BY block_id").fetchall()
        assert len(blocks) == 6
        assert all(json.loads(raw) == [WORDS.get(
            {"ac": 0x0480, "pv": 0x0584, "battery": 0x0604}[name] + i, 0)
            for i in range({"ac": 62, "pv": 6, "battery": 6}[name])]
            for name, raw in blocks[::3])
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT version FROM schema_info").fetchone()[0] == 9
    finally:
        store.close()
    queries = EvidenceQueries(database)
    latest = queries.latest("inverter_1")
    assert latest["cycle"] is not None
    assert latest["measurements"]


def test_current_interface_metadata_is_explicitly_current_only(tmp_path):
    database = tmp_path / "api.sqlite"
    token = _token_file(tmp_path)
    remote = _interface("remote", "Remote RS485", "remote_rtu",
                        address="gateway.invalid", port=8443,
                        gateway_channel="inverter_1", token_file=str(token),
                        network_timeout_s=4.0)
    logger = _interface("logger", "SOLARMAN", "solarman_v5",
                        address="192.0.2.10", logger_serial=99, port=8899)
    config = _write_config(tmp_path, [
        _device("inverter_1", interfaces=[logger, remote], active="remote")])
    settings = load_settings(config)
    device = settings.devices[0]
    device = replace(device, id="inverter_1", name="Inverter 1")
    store = Store(database)
    try:
        acquire_cycle(device, SimpleWordTransport(dict(WORDS)), BASE_CATALOGUE, store)
    finally:
        store.close()
    settings = Settings(str(database), CATALOGUE_PATH, (device,))

    async def check():
        app = create_app(settings, {device.id: BASE_CATALOGUE}, database,
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            listing = await (await client.get("/api/v1/devices")).json()
            item = listing["devices"][0]
            assert item["transport"] == "remote_rtu"
            assert item["port"] == 8443
            assert item["communication"]["state"] == "configured"
            assert item["communication"]["active_interface"] == "remote"
            assert "current_configuration_only" in item["transport_provenance"]
            assert "schema v9" in item["communication"]["historical_provenance"]
            interfaces = {entry["id"]: entry for entry in item["interfaces"]}
            assert interfaces["remote"]["selected"] is True
            assert interfaces["logger"]["selected"] is False
            assert interfaces["logger"]["status"] == "not_selected_not_polled"
            assert interfaces["logger"]["status_label"] == "Not selected — not polled"
            assert interfaces["logger"]["parameters"]["logger_serial"] is None
            assert interfaces["logger"]["parameters"]["logger_serial_configured"] is True
            assert interfaces["remote"]["parameters"]["token_file_configured"] is True
            assert "token_file" not in interfaces["remote"]["parameters"]
            details = await (await client.get(
                "/api/v1/devices/inverter_1/diagnostics")).json()
            assert details["communication"]["interfaces"]
            assert details["identity_verification"]["state"] == "unverified"
    asyncio.run(check())


class IdentityTransport:
    def __init__(self, serial_text=None, *, fail_serial=False, fail_optional=False):
        self.serial_text = serial_text
        self.fail_serial = fail_serial
        self.fail_optional = fail_optional
        self.calls = []

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address == 0x0445:
            if self.fail_serial:
                raise TransportTimeoutError("synthetic identity timeout")
            return ascii_words(self.serial_text or "")
        if self.fail_optional:
            raise TransportTimeoutError("synthetic optional identity timeout")
        if address in (0x0040, 0x0440):
            return [0, 0, 0, 0]
        if address == 0x044D:
            return ascii_words("V1.2", count=count)
        if address in (0x044F, 0x0453, 0x0457):
            return [0x5631, 0x3230, 0x3030, 0x35]
        return [WORDS.get(address + offset, 0) for offset in range(count)]

    def disconnect(self):
        pass


def _identity_device(policy="provisional", expected="EXPECTED123456"):
    return replace(
        get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab"),
        id="identity_device", name="Identity device", enabled=True,
        transport="solarman_v5", address="192.0.2.10", logger_serial=0,
        catalogue="sofar_hyd_g3", inverter_serial=expected,
        identity_policy=policy)


def test_known_identity_mismatch_blocks_persistence_and_preserves_history(tmp_path):
    device = _identity_device("provisional", "EXPECTED123456")
    store = Store(tmp_path / "identity-mismatch.sqlite")
    try:
        # Pre-existing history must remain unchanged.
        acquire_cycle(device, SimpleWordTransport(dict(WORDS)), BASE_CATALOGUE, store)
        before_measurements = store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0]
        transport = IdentityTransport("OTHERIDENTITY9")
        control = AcquisitionControl(device.id)
        assert run_worker(device, lambda _d: transport, BASE_CATALOGUE, store,
                          cycles=1, control=control) == 1
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] == before_measurements
        failure = store.db.execute(
            "SELECT outcome, error FROM blocks ORDER BY block_id DESC LIMIT 1"
        ).fetchone()
        assert failure[0] == "identity_mismatch"
        assert "IdentityVerificationError" in failure[1]
        assert transport.calls == [(0x0445, 7)]
        snapshot = control.snapshot()
        assert snapshot["identity_verification"]["state"] == "mismatch"
        assert snapshot["identity_verification"]["blocked"] is True
    finally:
        store.close()


def test_unavailable_identity_is_explicit_provisional_or_strict_block(tmp_path):
    device = _identity_device("provisional")
    store = Store(tmp_path / "provisional.sqlite")
    try:
        transport = IdentityTransport(fail_serial=True)
        control = AcquisitionControl(device.id)
        assert run_worker(device, lambda _d: transport, BASE_CATALOGUE, store,
                          cycles=1, control=control) == 1
        # Provisional policy allows acquisition while explicitly unverified.
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] > 0
        assert control.snapshot()["identity_verification"]["state"] == "unavailable"
        assert control.snapshot()["identity_verification"]["blocked"] is False
        assert transport.calls[0] == (0x0445, 7)
    finally:
        store.close()

    strict_device = _identity_device("strict")
    strict_store = Store(tmp_path / "strict.sqlite")
    try:
        transport = IdentityTransport(fail_serial=True)
        control = AcquisitionControl(strict_device.id)
        assert run_worker(strict_device, lambda _d: transport, BASE_CATALOGUE,
                          strict_store, cycles=1, control=control) == 1
        assert strict_store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] == 0
        assert strict_store.db.execute(
            "SELECT outcome FROM blocks ORDER BY block_id DESC LIMIT 1"
        ).fetchone()[0] == "identity_unverified"
        assert control.snapshot()["identity_verification"]["blocked"] is True
    finally:
        strict_store.close()


def test_strict_verified_identity_allows_measurement_persistence(tmp_path):
    device = _identity_device("strict", "EXPECTED123456")
    store = Store(tmp_path / "verified.sqlite")
    try:
        transport = IdentityTransport("EXPECTED123456")
        control = AcquisitionControl(device.id)
        assert run_worker(device, lambda _d: transport, BASE_CATALOGUE, store,
                          cycles=1, control=control) == 1
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] > 0
        status = control.snapshot()["identity_verification"]
        assert status["state"] == "verified" and status["verified"] is True
        assert status["blocked"] is False
        assert transport.calls[0] == (0x0445, 7)
    finally:
        store.close()


def test_stored_reviewed_identity_reference_blocks_alternative_mismatch(tmp_path):
    store = Store(tmp_path / "stored-reference.sqlite")
    try:
        device = _identity_device("provisional", "OLDREFERENCE01")
        store.begin_auxiliary("snap-1", device.id, "device_metadata",
                              datetime.now(timezone.utc).isoformat(),
                              "sofar_g3_aux_122_research", "0.4.0-candidate4",
                              "ari-sofar-aux/0.4.0")
        block_id = store.add_auxiliary_block(
            "snap-1", "inverter_serial_14",
            __import__("ari_sofar.measurements", fromlist=["BlockResult"]).BlockResult(
                "inverter_serial_14", 0x0445, 7, datetime.now(timezone.utc),
                datetime.now(timezone.utc), 1, tuple(ascii_words("STOREDREF12345")),
                "success"))
        store.add_auxiliary_value(block_id, "STOREDREF12345", "identifier", None,
                                  "documented_unverified",
                                  "SOFAR reviewed identity", "ari-sofar-aux/0.4.0")
        store.finish_auxiliary("snap-1", datetime.now(timezone.utc).isoformat(),
                               status="completed")
        assert stored_inverter_serial(store, device.id) == "STOREDREF12345"
        no_expected = replace(device, inverter_serial="")
        transport = IdentityTransport("DIFFERENT12345")
        assert run_worker(no_expected, lambda _d: transport, BASE_CATALOGUE,
                          store, cycles=1) == 1
        assert store.db.execute(
            "SELECT outcome FROM blocks WHERE outcome='identity_mismatch' "
            "ORDER BY block_id DESC LIMIT 1").fetchone()[0] == \
            "identity_mismatch"
    finally:
        store.close()


def test_local_and_remote_rtu_do_not_import_pyserial():
    import subprocess
    import sys
    code = (
        "import sys; sys.modules['serial'] = None; "
        "import ari_sofar.cli, ari_sofar.web.application, "
        "ari_sofar.transport.remote_rtu, ari_sofar.gateway.storage" if False else
        "import sys; sys.modules['serial'] = None; "
        "import ari_sofar.cli, ari_sofar.web.application; "
        "import ari_sofar.transport.remote_rtu; "
        "from ari_sofar.transport.factory import supported_transport_ids; "
        "assert 'remote_rtu' in supported_transport_ids(); "
        "import ari_sofar.gateway.config, ari_sofar.gateway.protocol"
    )
    result = subprocess.run([sys.executable, "-c", code],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("placeholder", ["Not verified", "Not configured", "not verified"])
def test_legacy_placeholder_inverter_serial_is_unavailable_not_expected(tmp_path, placeholder):
    device = _identity_device("provisional", placeholder)
    transport = IdentityTransport("ACTUALSERIAL123")
    status = verify_inverter_identity(
        device, lambda address, count: transport.read_holding_registers(address, count))
    assert status["state"] == "provisional"
    assert status["verified"] is False
    assert status["blocked"] is False
    assert status["expected_reference_present"] is False
    assert status["observed"]["serial_matches"] is None
    # Legacy provisional acquisition proceeds; placeholder is not a mismatch.
    store = Store(tmp_path / f"placeholder-{placeholder.replace(' ', '_')}.sqlite")
    try:
        control = AcquisitionControl(device.id)
        transport = IdentityTransport("ACTUALSERIAL123")
        assert run_worker(device, lambda _d: transport, BASE_CATALOGUE, store,
                          cycles=1, control=control) == 1
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] > 0
        snapshot = control.snapshot()["identity_verification"]
        assert snapshot["state"] == "provisional"
        assert snapshot["blocked"] is False
        assert not store.db.execute(
            "SELECT 1 FROM blocks WHERE outcome='identity_mismatch' LIMIT 1").fetchone()
    finally:
        store.close()
