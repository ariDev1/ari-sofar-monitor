"""Focused synthetic tests for Phase 3B Option D shared acquisition.

No physical serial port, gateway, inverter, production DB or Viewer is used.
All HTTP endpoints and transports run on isolated loopback/temporary files.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request

import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device, load_settings
from ari_sofar.ems_controller.config import load_controller_config
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.snapshot_client import SnapshotReadClient
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.config import (
    LocalAcquisitionConfigError, load_local_acquisition_config,
)
from ari_sofar.local_acquisition.ownership import (
    AUTONOMOUS_CONTROL, LOCAL_ACQUISITION, MANUAL_CONTROL,
    AcquisitionOwnership, OwnershipConflictError,
)
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.recorder import (
    HISTORY_CONTRACT, LocalAcquisitionRecorder,
)
from ari_sofar.local_acquisition.plan import (
    ALL_SPECS, ESSENTIAL_SPECS, MASK_NAMES, PHASE3A_MEASURED_LATENCY_S,
)
from ari_sofar.storage import Store
from ari_sofar.transport.errors import TransportModbusExceptionError
from ari_sofar.transport.factory import build_transport, supported_transport_ids
from ari_sofar.transport.shared_snapshot import (
    SharedSnapshotTransport, SharedSnapshotTransportError,
)

ROOT = Path(__file__).parents[1]


class FakeClock:
    def __init__(self, base=None):
        self.now = 0.0
        self.base = base or datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)

    def monotonic(self):
        return self.now

    def wall(self):
        return self.base + timedelta(seconds=self.now)

    def advance(self, seconds):
        self.now += seconds


def _mask_words() -> list[int]:
    return [0xFFFF] * 4


def _i32(value: int) -> tuple[int, int]:
    raw = value & 0xFFFFFFFF
    return (raw >> 16) & 0xFFFF, raw & 0xFFFF


def _words() -> dict[int, int]:
    words: dict[int, int] = {}
    for base in (0x0400, 0x06C0, 0x0640, 0x1100, 0x1180, 0x9000, 0x0500):
        for index, word in enumerate(_mask_words()):
            words[base + index] = word
    words[0x1110] = 3
    words[0x1184], words[0x1185] = 0, 0
    for address, value in ((0x1187, 0), (0x1189, 100), (0x118B, 400)):
        high, low = _i32(value)
        words[address], words[address + 1] = high, low
    words.update({
        0x0404: 2, 0x0604: 4000, 0x0605: 26, 0x0606: 10,
        0x0607: 7, 0x0608: 70, 0x0609: 99,
        0x900E: 70, 0x900F: 4000, 0x9010: 26, 0x9011: 70,
        0x9012: 70, 0x9013: 99, 0x9014: 0, 0x9015: 0,
        0x9016: 0, 0x9017: 0, 0x900B: 10033,
        0x0644: 266, 0x0645: 1333,
        0x06CC: 675,
        0x6044: 1, 0x6020: 2, 0x6021: 21, 0x6022: 21,
        0x602C: 3990, 0x602D: 533, 0x602E: 1, 0x602F: 10,
    })
    return words


BASE_WORDS = _words()


class FakeReadTransport:
    def __init__(self, words=None, *, fail=False, on_read=None):
        self.words = dict(BASE_WORDS)
        if words:
            self.words.update(words)
        self.fail = fail
        self.on_read = on_read
        self.calls = []
        self.disconnected = False

    def read_holding_registers(self, address, quantity):
        self.calls.append((address, quantity))
        if self.on_read:
            self.on_read(address, quantity)
        if self.fail:
            raise TimeoutError("synthetic read timeout")
        return [self.words.get(address + offset, 0)
                for offset in range(quantity)]

    def write_holding_register(self, *args, **kwargs):
        raise AssertionError("local acquisition must never write")

    def write_multiple_registers(self, *args, **kwargs):
        raise AssertionError("local acquisition must never write")

    def disconnect(self):
        self.disconnected = True


def _write_local_config(tmp_path: Path, **overrides) -> Path:
    token = tmp_path / "gateway.token"
    token.write_text("read-token")
    token.chmod(0o600)
    api_token = tmp_path / "api.token"
    api_token.write_text("api-token")
    api_token.chmod(0o600)
    settings = {
        "enabled": True,
        "device_id": "inverter_home",
        "owner_id": "test-local-owner",
        "poll_interval_s": 1.0,
        "cycle_budget_s": 0.90,
        "max_control_blocks_per_cycle": 20,
        "snapshot_max_age_s": 3.0,
        "state_interval_s": 5.0,
        "dc_bus_interval_s": 5.0,
        "mode_interval_s": 5.0,
        "battery_limits_interval_s": 5.0,
        "passive_fault_bms_interval_s": 10.0,
        "mask_refresh_s": 300.0,
        "state_dir": str(tmp_path / "state"),
    }
    settings.update(overrides)
    lines = []
    for key, value in settings.items():
        if isinstance(value, bool):
            rendered = str(value).lower()
        elif isinstance(value, (int, float)):
            rendered = str(value)
        else:
            rendered = json.dumps(value)
        lines.append(f"{key} = {rendered}")
    lines.extend([
        "[gateway]",
        'address = "127.0.0.1"',
        "port = 8080",
        'channel = "inverter_1"',
        "slave_id = 1",
        f'token_file = "{token}"',
        "use_tls = false",
        "network_timeout_s = 4.0",
        "[api]",
        "enabled = true",
        'bind_address = "127.0.0.1"',
        "port = 28082",
        f'token_file = "{api_token}"',
        "request_timeout_s = 4.0",
        "[event_log]",
        "max_bytes = 1048576",
        "max_files = 4",
        "fsync = false",
    ])
    path = tmp_path / "local.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path



def _seed_known_pcu_identities(owner):
    """Synthetic verified module identities for tests exercising fresh PCU."""
    identities = {
        1: {"module_id": 1, "serial_ascii": "ARI-PCU-0001",
            "raw_words": [1], "source": "synthetic_fixture"},
        2: {"module_id": 2, "serial_ascii": "ARI-PCU-0002",
            "raw_words": [2], "source": "synthetic_fixture"},
    }
    owner._pcu_known_identities = lambda: {
        key: dict(value) for key, value in identities.items()}
    return owner

def _owner(tmp_path, transport=None, clock=None, **overrides):
    config = load_local_acquisition_config(_write_local_config(tmp_path, **overrides))
    clock = clock or FakeClock()
    return LocalAcquisitionOwner(config, transport=transport or FakeReadTransport(),
                                 clock=clock.monotonic, wall_clock=clock.wall), clock


class _DeviceRefusedTransport(FakeReadTransport):
    """Refuse one exact register range with Modbus exception 0x03."""

    def __init__(self, address: int = 0x9000, quantity: int = 4):
        super().__init__()
        self.refused_range = (address, quantity)
        self.refuse = True

    def read_holding_registers(self, address, quantity):
        if self.refuse and (address, quantity) == self.refused_range:
            self.calls.append((address, quantity))
            exc = TransportModbusExceptionError(
                "Modbus exception response for FC03: code 0x03 "
                "(illegal data value)", exception_code=3)
            exc.raw_hex = "01 83 03 01 31"
            raise exc
        return super().read_holding_registers(address, quantity)


def _write_controller_config(tmp_path: Path, *, snapshot_port: int,
                             poll=10.0, freshness=30.0) -> Path:
    token = tmp_path / "snapshot.token"
    token.write_text("api-token")
    token.chmod(0o600)
    path = tmp_path / "controller.toml"
    path.write_text(f'''enabled = true
device_id = "inverter_home"
profile = "fixed_passive"
source = "snapshot"
poll_interval_s = {poll}
freshness_max_age_s = {freshness}
mask_refresh_s = 300.0
mask_max_age_s = 360.0
state_persist_interval_s = 60.0
state_dir = "{tmp_path / 'controller-state'}"

[desired]
mode = 3
gdes_w = 0
blo_w = 100
bup_w = 400
timeout_s = 0
timeout_action = 0

[gateway]
address = "127.0.0.1"
port = 8080
channel = "inverter_1"
slave_id = 1
token_file = "{tmp_path / 'gateway.token'}"
use_tls = false
network_timeout_s = 4.0

[snapshot]
address = "127.0.0.1"
port = {snapshot_port}
token_file = "{token}"
use_tls = false
network_timeout_s = 4.0

[api]
enabled = false
bind_address = "127.0.0.1"
port = 18090
token_file = "{tmp_path / 'controller-api.token'}"

[event_log]
max_bytes = 1048576
max_files = 4
fsync = false
''', encoding="utf-8")
    return path


class _OwnerSnapshotClient:
    """Controller-side fake: only GET snapshot; on-demand must not be called."""

    def __init__(self, owner):
        self.owner = owner
        self.fetch_count = 0

    def fetch_snapshot(self):
        self.fetch_count += 1
        return self.owner.snapshot()

    def request_read(self, *args, **kwargs):
        raise AssertionError("shadow controller must only consume snapshots")

    def close(self):
        pass


class _FakeSnapshotClient:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.fetch_count = 0
        self.request_calls = []
        self.request_response = None

    def fetch_snapshot(self):
        self.fetch_count += 1
        return self.snapshot

    def request_read(self, address, quantity, *, timeout_s=4.0,
                     request_id=None):
        self.request_calls.append((address, quantity, timeout_s))
        if self.request_response is None:
            return {"request_status": "failure",
                    "error_category": "snapshot_on_demand_failed",
                    "error": "no synthetic response"}
        return self.request_response

    def close(self):
        pass


def test_local_config_example_and_validation():
    config = load_local_acquisition_config(
        ROOT / "config.local-acquisition.example.toml")
    assert config.enabled is False
    assert config.device_id == "inverter_home"
    assert config.poll_interval_s == 1.0
    assert config.cycle_budget_s == 0.90
    assert config.passive_fault_bms_interval_s == 5.0
    assert config.max_control_blocks_per_cycle == 3
    assert config.public_dict()["read_only"] is True
    assert config.public_dict()["physical_write_capability"] is False
    assert config.public_dict()["command_credentials_configured"] is False
    assert config.recording.enabled is True
    assert config.recording.retention_hours == 48.0
    assert config.recording.max_rows == 4_000_000
    assert config.public_dict()["recording"]["additional_modbus_requests"] is False
    snapshot_example = load_controller_config(
        ROOT / "config.ems-controller.snapshot.example.toml")
    assert snapshot_example.source == "snapshot"
    assert snapshot_example.snapshot is not None
    assert snapshot_example.freshness_max_age_s == 15.0
    with pytest.raises(ValueError):
        load_controller_config(ROOT / "config.local-acquisition.example.toml")


def test_multidevice_shared_snapshot_interfaces_do_not_collide(tmp_path):
    """ARI and Labor may each have an independent shared_snapshot endpoint."""
    token = tmp_path / "token"
    token.write_text("api-token")
    token.chmod(0o600)
    config = tmp_path / "monitor.toml"
    config.write_text(f'''database = "{tmp_path / 'db.sqlite'}"
catalogue = "{ROOT / 'registers/sofar_hyd_g3.toml'}"

[[devices]]
id = "inverter_home"
name = "ARI"
enabled = true
catalogue = "sofar_hyd_g3_v06"
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "local_snapshot"
transport = "shared_snapshot"
address = "127.0.0.1"
port = 18082
enabled = true
token_file = "{token}"
use_tls = false

[[devices]]
id = "inverter_lab"
name = "Labor"
enabled = true
catalogue = "sofar_hyd_g3_v06"
active_interface = "local_snapshot"

[[devices.interfaces]]
id = "local_snapshot"
transport = "shared_snapshot"
address = "127.0.0.1"
port = 18083
enabled = true
token_file = "{token}"
use_tls = false
''', encoding="utf-8")
    settings = load_settings(config)
    assert not settings.invalid_devices
    assert {tuple(d.id for d in settings.devices)} == {("inverter_home", "inverter_lab")}
    by_id = {d.id: d for d in settings.devices}
    assert by_id["inverter_home"].port == 18082
    assert by_id["inverter_lab"].port == 18083
    assert by_id["inverter_home"].transport == "shared_snapshot"
    assert by_id["inverter_lab"].transport == "shared_snapshot"


def test_local_acquisition_accepts_stable_custom_device_identity(tmp_path):
    """A site can name another physical inverter without reusing old IDs."""
    config = load_local_acquisition_config(_write_local_config(
        tmp_path, device_id="inverter_lab_2", firmware="V120005",
        protocol_version="01.36"))
    assert config.device_id == "inverter_lab_2"
    assert config.firmware == "V120005"
    assert config.protocol_version == "01.36"
    assert config.pcu_enabled is False
    bad_dir = tmp_path / "bad-id"
    bad_dir.mkdir()
    with pytest.raises(ValueError, match="device_id must start"):
        load_local_acquisition_config(
            _write_local_config(bad_dir, device_id="../inverter_lab_2"))
    pcu_dir = tmp_path / "custom-pcu"
    pcu_dir.mkdir()
    pcu_config = _write_local_config(pcu_dir, device_id="inverter_lab_2")
    pcu_config.write_text(
        pcu_config.read_text(encoding="utf-8") +
        "\n[pcu_commissioning]\nenabled = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ARI V120005-only"):
        load_local_acquisition_config(pcu_config)


def test_labor_local_acquisition_config_pcu_disabled_and_snapshot(tmp_path):
    """Labor local owner works without copying ARI PCU assumptions."""
    transport = FakeReadTransport()
    owner, clock = _owner(
        tmp_path, transport, device_id="inverter_lab",
        owner_id="toshi-local-acquisition")
    try:
        assert owner.config.device_id == "inverter_lab"
        assert owner.config.pcu_enabled is False
        snapshot = owner.run_cycle()
        assert snapshot["device_id"] == "inverter_lab"
        assert snapshot["read_only"] is True
        assert snapshot["physical_write_capability"] is False
        assert snapshot["owner_id"] == "toshi-local-acquisition"
        # PCU intervals are neither requested nor published for Labor when
        # pcu_enabled is false; all essential/control reads still complete.
        assert all(address not in (0x6044, 0x6020, 0x602C)
                   for address, _quantity in transport.calls)
        assert not any(name.startswith("pcu_") for name in snapshot["blocks"])
        assert snapshot["blocks"]["battery"]["outcome"] == "success"
        assert snapshot["blocks"]["ac"]["outcome"] == "success"
        assert snapshot["blocks"]["passive_schedule"]["outcome"] == "success"
        clock.advance(1.0)
        second = owner.run_cycle()
        assert second["sequence"] == 2
        # An explicit ARI-only PCU selector authority setting is rejected for
        # Labor rather than silently copied.
        bad_dir = tmp_path / "bad"
        bad_dir.mkdir()
        bad_config = _write_local_config(bad_dir, device_id="inverter_lab")
        bad_config.write_text(
            bad_config.read_text(encoding="utf-8") +
            "\n[pcu_commissioning]\nenabled = true\n",
            encoding="utf-8")
        with pytest.raises(ValueError, match="ARI V120005-only"):
            load_local_acquisition_config(bad_config)
    finally:
        owner.close()


def test_labor_shared_snapshot_viewer_routes_and_history(tmp_path):
    """Labor Viewer consumes Toshi/Labor shared snapshot summaries only."""
    import asyncio
    import urllib.parse
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface, Device, Settings
    from ari_sofar.storage import Store
    from ari_sofar.web.application import create_app
    from dataclasses import replace as dc_replace

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, device_id="inverter_lab",
        owner_id="toshi-local-acquisition")
    api = LocalAcquisitionApi(
        dc_replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_lab", name="Labor", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 8KTL-3PH", firmware="V112351",
        protocol_version="01.08", poll_interval=1.0,
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Toshi local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    db = tmp_path / "viewer.sqlite"
    Store(db).close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(
        database=str(db),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)
    try:
        owner.run_cycle()
        for _ in range(60):
            clock.advance(1.0)
            owner.run_cycle()
        owner.runtime.flush(timeout=3.0)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=600)).isoformat()
        query = urllib.parse.urlencode({
            "start": start, "end": end, "channel": "battery1_power",
            "limit": 10,
        })

        async def check():
            app = create_app(settings, {"inverter_lab": catalogue}, str(db),
                             start_workers=False)
            async with TestClient(TestServer(app)) as client:
                response = await client.get(
                    "/api/v1/devices/inverter_lab/latest")
                assert response.status == 200
                latest = await response.json()
                assert latest["device_id"] == "inverter_lab"
                assert latest["snapshot"]["device_id"] == "inverter_lab"
                by_name = {m["name"]: m for m in latest["measurements"]}
                assert by_name["battery1_power"]["value"] == 100.0
                # No Labor cycle rows are persisted on the Workstation.
                connection = Store(db).db
                try:
                    assert connection.execute(
                        "SELECT COUNT(*) FROM cycles WHERE device_id='inverter_lab'"
                    ).fetchone()[0] == 0
                finally:
                    connection.close()
                response = await client.get(
                    f"/api/v1/devices/inverter_lab/local-history?{query}")
                assert response.status == 200
                payload = await response.json()
                assert payload["online"] is True
                assert payload["device_id"] == "inverter_lab"
                assert payload["samples"]
                response = await client.get(
                    f"/api/v1/devices/inverter_lab/energy?{query}")
                assert response.status == 200
                energy = await response.json()
                assert energy["device_id"] == "inverter_lab"
                assert energy["status"] == "calculated"
        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_local_owner_snapshot_contract_provenance_and_no_write(tmp_path):
    transport = FakeReadTransport()
    owner, clock = _owner(tmp_path, transport)
    _seed_known_pcu_identities(owner)
    snapshot = owner.run_cycle()
    assert snapshot["contract"] == "ari_sofar_local_acquisition_snapshot_v1"
    assert snapshot["read_only"] is True
    assert snapshot["physical_write_capability"] is False
    assert snapshot["command_credentials_configured"] is False
    assert snapshot["sequence"] == 1
    assert snapshot["device_id"] == "inverter_home"
    assert snapshot["cycle_started_at"]
    assert snapshot["cycle_completed_at"]
    assert snapshot["ownership"]["lease"]["mode"] == LOCAL_ACQUISITION
    assert len(snapshot["blocks"]) == len(ALL_SPECS)
    for spec in ALL_SPECS:
        block = snapshot["blocks"][spec.name]
        assert block["address"] == spec.address
        assert block["count"] == spec.count
        assert block["outcome"] == "success"
        assert block["fresh"] is True
        assert block["raw_words"] is not None
        assert block["request_started_at"] and block["response_received_at"]
        assert block["observed_sequence"] == 1
        assert block["source"] == "local_acquisition"
        assert block["provenance"]["device_id"] == "inverter_home"
        assert block["provenance"]["gateway_channel"] == "inverter_1"
        assert block["provenance"]["write_capability"] is False
    assert snapshot["blocks"]["energy_storage_mode"]["raw_words"] == [3]
    assert snapshot["blocks"]["passive_schedule"]["raw_words"] == [0, 0, 0, 100, 0, 400]
    assert snapshot["blocks"]["battery"]["raw_words"] == [4000, 26, 10, 7, 70, 99]
    # No duplicate requests for the same block inside its schedule interval.
    calls_before = len(transport.calls)
    clock.advance(1.0)
    owner.run_cycle()
    new_calls = transport.calls[calls_before:]
    assert not any(address == 0x1110 and quantity == 1
                   for address, quantity in new_calls)  # mode interval 5s
    assert any(address == 0x0480 and quantity == 62
               for address, quantity in new_calls)  # essential 1s
    owner.close()
    assert transport.disconnected is True


def test_device_refused_block_degrades_with_cooldown_and_blocks_bms(
        tmp_path):
    clock = FakeClock()
    transport = _DeviceRefusedTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, mask_refresh_s=300.0,
        mode_interval_s=5.0)
    try:
        first = owner.run_cycle()
        mask = first["blocks"]["bms_system_mask"]
        assert mask["outcome"] == "device_refused"
        assert mask["fresh"] is False
        assert mask["raw_words"] is None
        assert mask["error_category"] == "modbus_exception"
        assert mask["modbus_exception_code"] == 3
        assert mask["raw_bytes_hex"] == "01 83 03 01 31"
        assert mask["device_refused"] is True
        assert mask["limitation"] == "bms_system_mask_device_refused_0x03"
        assert mask["device_refused_cooldown_s"] == 60.0
        assert first["cycle_outcome"] == "degraded"
        assert first["communication_outcome"] == "degraded"
        assert first["limitations"] == [
            "bms_system_mask_device_refused_0x03"]
        assert first["degraded_blocks"] == ["bms_system_mask"]
        assert first["blocks"]["ac"]["outcome"] == "success"
        assert first["blocks"]["battery"]["outcome"] == "success"
        for name in ("bms_realtime", "bms_alarms", "bms_version"):
            assert first["blocks"][name]["outcome"] == "capability_unknown"
        assert owner.status()["cycle_outcome"] == "degraded"
        assert owner.status()["degraded_cycles"] == 1
        assert owner.failed_cycles == 0
        refused_refusals_after_first = transport.calls.count((0x9000, 4))

        calls_before = len(transport.calls)
        clock.advance(1.0)
        second = owner.run_cycle()
        assert transport.calls[calls_before:].count((0x9000, 4)) == 0
        assert transport.calls.count((0x9000, 4)) == \
            refused_refusals_after_first
        assert second["cycle_outcome"] == "degraded"
        assert second["blocks"]["bms_system_mask"]["outcome"] == \
            "device_refused"
        assert second["blocks"]["bms_system_mask"][
            "device_refused_remaining_s"] > 0
        assert second["blocks"]["ac"]["outcome"] == "success"
        assert owner.failed_cycles == 0

        # Controller consumes the stable device-refused snapshot as degraded,
        # not communication lost, and exposes the limitation/blocker.
        controller_dir = tmp_path / "controller"
        controller_dir.mkdir()
        controller_config = load_controller_config(
            _write_controller_config(
                controller_dir, snapshot_port=18082))
        adapter = SnapshotReadClient(
            controller_config.snapshot, client=_OwnerSnapshotClient(owner),
            clock=clock.monotonic, wall_clock=clock.wall)
        controller = ShadowController(
            controller_config, client=adapter,
            clock=clock.monotonic, wall_clock=clock.wall)
        try:
            report = controller.run_cycle()
            assert report["communication"]["state"] == "degraded"
            assert "bms_system_mask_device_refused_0x03" in \
                report["limitations"]
            assert "bms_system_mask_device_refused" in report["blockers"]
            assert report["overall_status"] == "cannot_verify"
            second_report = controller.run_cycle()
            controller_events = [
                event["event"] for event in controller.events(
                    limit=100)["events"]]
            assert second_report["communication"]["state"] == "degraded"
            assert "communication_lost" not in controller_events
            assert "communication_recovered" not in controller_events
        finally:
            controller.close()

        # Cooldown expiry re-probes the refused interval exactly once per
        # cycle; recovery clears the degraded limitation.
        transport.refuse = False
        clock.advance(60.0)
        calls_before_retry = len(transport.calls)
        third = owner.run_cycle()
        assert transport.calls[calls_before_retry:].count((0x9000, 4)) == 1
        assert third["blocks"]["bms_system_mask"]["outcome"] == "success"
        assert third["cycle_outcome"] == "complete_success"
        assert third["limitations"] == []
        assert third["degraded_blocks"] == []
    finally:
        owner.close()


def test_transient_timeout_remains_communication_failure(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport(fail=True)
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        assert snapshot["cycle_outcome"] == "communication_failure"
        assert snapshot["communication_outcome"] in (
            "partial_failure", "no_reads")
        assert snapshot["limitations"] == []
        assert snapshot["blocks"]["ac"]["outcome"] == "communication_error"
        assert snapshot["blocks"]["ac"]["error_category"] == "timeout"
        assert owner.failed_cycles == 1
        assert owner.degraded_cycles == 0
    finally:
        owner.close()


def test_local_owner_stale_and_failed_blocks_never_substitute(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    assert owner.run_cycle()["blocks"]["passive_schedule"]["raw_words"] == \
        [0, 0, 0, 100, 0, 400]
    transport.fail = True
    clock.advance(16.0)
    snapshot = owner.run_cycle()
    block = snapshot["blocks"]["energy_storage_mode"]
    # With all communication failing, the governing capability mask cannot be
    # acquired: the gated block records an explicit capability skip instead of
    # requesting an unverified address.
    assert block["outcome"] in ("capability_unknown", "mask_not_acquired")
    assert block["fresh"] is False
    assert block["raw_words"] is None
    assert block["capability_status"] == "unknown"
    assert "timeout" in (block["error"] or "")
    # previous success is retained separately and marked stale, never current.
    assert block["last_success"] is not None
    assert block["last_success"]["raw_words"] == [3]
    assert block["last_success"]["stale"] is True
    transport.fail = False
    clock.advance(5.0)
    recovered = owner.run_cycle()
    assert recovered["blocks"]["energy_storage_mode"]["outcome"] == "success"
    # Freshness expiry turns a successful block stale without fabricating data.
    clock.advance(4.0)
    stale = owner.snapshot()
    assert stale["blocks"]["ac"]["outcome"] == "stale"
    assert stale["blocks"]["ac"]["raw_words"] is None
    assert stale["blocks"]["ac"]["fresh"] is False
    owner.close()


def test_local_owner_first_cycle_uses_gateway_session_once_known(tmp_path):
    class FirstCycleSessionTransport(FakeReadTransport):
        def __init__(self):
            super().__init__()
            self.session = None

        def read_holding_registers(self, address, quantity):
            words = super().read_holding_registers(address, quantity)
            if self.session is None:
                self.session = "first-cycle-session"
            return words

        def diagnostics(self):
            return {"last_gateway_session_id": self.session}

    clock = FakeClock()
    transport = FirstCycleSessionTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        assert snapshot["gateway"]["gateway_session_id"] == \
            "first-cycle-session"
        successful = [
            (name, block) for name, block in snapshot["blocks"].items()
            if block["outcome"] == "success"]
        assert successful
        assert any(name in MASK_NAMES for name, _block in successful)
        for name, block in successful:
            assert block["provenance"]["gateway_session_id"] == \
                "first-cycle-session", (name, block["provenance"])
    finally:
        owner.close()


def test_local_owner_uses_phase3a_measured_timings_and_spreads_control(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock, max_control_blocks_per_cycle=1)

    class _Timing:
        def estimate(self, spec, now=None):
            return PHASE3A_MEASURED_LATENCY_S.get(spec.name, 0.06)

        def estimate_range(self, address, count, now=None):
            return 0.06

        def record(self, spec, latency_ms, now=None):
            return None

    owner._timing = _Timing()
    # Simulate real elapsed time during reads via clock advance.
    transport.on_read = lambda address, quantity: clock.advance(
        PHASE3A_MEASURED_LATENCY_S.get("ac" if address == 0x0480 else
                                       "pv", 0.065))
    snapshot = owner.run_cycle()
    assert snapshot["scheduling"]["timing_basis"] == \
        "phase3a_measured_defaults_plus_recent_max"
    assert snapshot["scheduling"]["last_control_blocks"] <= 1
    # Essential blocks were all attempted in first cycle.
    addresses = {address for address, _ in transport.calls}
    for _name, address, _count in (
            ("ac", 0x0480, 62), ("pv", 0x0584, 6), ("battery", 0x0604, 6),
            ("load_mask", 0x0500, 4), ("load_total", 0x0504, 1),
            ("load_l1", 0x050C, 1), ("load_l2", 0x0514, 1),
            ("load_l3", 0x051C, 1)):
        assert address in addresses
    owner.close()


def test_protection_cadence_freshness_and_cycle_budget(tmp_path):
    from ari_sofar.local_acquisition.plan import spec_for_range

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(
        tmp_path, transport, clock,
        passive_fault_bms_interval_s=5.0,
        max_control_blocks_per_cycle=3)
    read_times = {name: [] for name in (
        "bms_realtime", "bms_alarms", "fault_words_1_18", "fault_words_19_30")}
    addresses = {
        "bms_realtime": (0x900E, 8),
        "bms_alarms": (0x9016, 2),
        "fault_words_1_18": (0x0405, 18),
        "fault_words_19_30": (0x0432, 12),
    }
    by_address = {value: name for name, value in addresses.items()}

    def on_read(address, quantity):
        name = by_address.get((address, quantity))
        if name is not None:
            read_times[name].append(clock.now)
        spec = spec_for_range(address, quantity)
        clock.advance(PHASE3A_MEASURED_LATENCY_S.get(
            spec.name if spec else "", 0.05))

    transport.on_read = on_read
    budget = owner.config.cycle_budget_s
    snapshot = None
    for _cycle in range(25):
        started = clock.now
        snapshot = owner.run_cycle()
        elapsed = clock.now - started
        assert elapsed <= budget + 1e-6
        for name in addresses:
            block = snapshot["blocks"][name]
            if block["outcome"] not in ("not_acquired", "missing"):
                assert block["outcome"] == "success", (name, block)
                assert block["fresh"] is True
                assert block["max_age_s"] <= 15.0
        remaining = owner.config.poll_interval_s - elapsed
        if remaining > 0:
            clock.advance(remaining)
    assert snapshot["communication_outcome"] == "success"
    for name, times in read_times.items():
        assert len(times) >= 4, (name, times)
        gaps = [later - earlier
                for earlier, later in zip(times, times[1:])]
        assert max(gaps) <= 6.5, (name, gaps)
    for spec_name in addresses:
        spec = ALL_SPECS[[spec.name for spec in ALL_SPECS].index(spec_name)]
        assert spec.interval_group == "bms_protection"
        assert owner._block_max_age_s(spec) == 12.5
    # An older/slower configured protection cadence is still capped at 15 s.
    clock_slow = FakeClock()
    (tmp_path / "slow").mkdir()
    slow_owner, _ = _owner(
        tmp_path / "slow", transport=FakeReadTransport(), clock=clock_slow,
        passive_fault_bms_interval_s=10.0)
    slow_spec = ALL_SPECS[[spec.name for spec in ALL_SPECS].index("bms_alarms")]
    assert slow_owner._block_max_age_s(slow_spec) == 15.0
    slow_owner.close()
    owner.close()


def test_local_owner_ownership_yield_manual_preempt_and_recovery(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    first = owner.run_cycle()
    assert first["communication_outcome"] == "success"
    calls_after_first = len(transport.calls)
    manual = owner.ownership.acquire(
        MANUAL_CONTROL, "operator", ttl_s=30.0, reason="manual control")
    assert manual["mode"] == MANUAL_CONTROL
    assert manual["write_authority"] is False
    # On-demand diagnostics also refuse while manual ownership is active.
    refused = owner.request_read(0x06C4, 8, timeout_s=0.2)
    assert refused["request_status"] == "failure"
    assert refused["error_category"] == "ownership_paused"
    clock.advance(1.0)
    paused = owner.run_cycle()
    assert paused["paused_for_ownership"] is True
    assert paused["communication_outcome"] == "paused_for_ownership"
    assert len(transport.calls) == calls_after_first  # yielded, no gateway reads
    # Conflict: another control mode cannot steal an active manual lease.
    with pytest.raises(OwnershipConflictError):
        owner.ownership.acquire(AUTONOMOUS_CONTROL, "controller", ttl_s=30.0)
    owner.ownership.release("operator", MANUAL_CONTROL)
    clock.advance(1.0)
    resumed = owner.run_cycle()
    assert resumed["paused_for_ownership"] is False
    assert resumed["ownership"]["lease"]["mode"] == LOCAL_ACQUISITION
    assert len(transport.calls) > calls_after_first
    events = [e["event"] for e in owner.events(limit=100)["events"]]
    assert "ownership_yielded" in events and "ownership_resumed" in events
    # Lease expiry also restores local acquisition.
    owner.ownership.acquire(MANUAL_CONTROL, "operator", ttl_s=5.0)
    clock.advance(6.0)
    recovered = owner.run_cycle()
    assert recovered["ownership"]["lease"]["mode"] == LOCAL_ACQUISITION
    owner.close()


def test_local_api_snapshot_not_blocked_by_waiting_on_demand_read(tmp_path):
    from dataclasses import replace

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    owner.run_cycle()
    api_token = tmp_path / "api.token"
    token_text = api_token.read_text()
    api = LocalAcquisitionApi(
        replace(owner.config.api, port=0), owner).start()
    base = f"http://127.0.0.1:{api.port}"
    holder = {}

    def waiting_request():
        req = urllib.request.Request(
            base + "/v1/read", method="POST",
            data=json.dumps({
                "request_id": "blocking-read", "address": 0x06C4,
                "quantity": 8, "timeout_s": 1.2,
            }).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token_text}"})
        with urllib.request.urlopen(req, timeout=4) as response:
            holder["payload"] = json.loads(response.read())

    thread = threading.Thread(target=waiting_request)
    thread.start()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not owner._pending:
        time.sleep(0.01)
    assert owner._pending
    try:
        started = time.monotonic()
        req = urllib.request.Request(
            base + "/v1/snapshot",
            headers={"Authorization": f"Bearer {token_text}"})
        with urllib.request.urlopen(req, timeout=1.0) as response:
            status = response.status
            snapshot = json.loads(response.read())
        elapsed = time.monotonic() - started
        assert status == 200
        assert snapshot["sequence"] >= 1
        # The old single-threaded HTTPServer blocked this request behind the
        # waiting on-demand read until its timeout.
        assert elapsed < 0.5
    finally:
        thread.join(4.0)
        api.stop()
        owner.close()


def test_local_owner_transient_timeout_does_not_starve_battery_limits_retry(
        tmp_path):
    from ari_sofar.local_acquisition.plan import SPEC_BY_NAME

    class TransientTimeoutTransport(FakeReadTransport):
        def __init__(self):
            super().__init__()
            self.failed_once = False

        def read_holding_registers(self, address, quantity):
            if address == 0x0644 and not self.failed_once:
                self.failed_once = True
                self.calls.append((address, quantity))
                time.sleep(0.15)
                raise TimeoutError("synthetic transient 0x0644 timeout")
            return super().read_holding_registers(address, quantity)

    clock = FakeClock()
    transport = TransientTimeoutTransport()
    owner, _ = _owner(
        tmp_path, transport, clock, poll_interval_s=0.5,
        cycle_budget_s=0.1, max_control_blocks_per_cycle=20,
        battery_limits_interval_s=1.0)
    spec = SPEC_BY_NAME["battery_current_limits"]
    try:
        first = owner.run_cycle()
        block = first["blocks"]["battery_current_limits"]
        assert block["outcome"] == "communication_error"
        assert block["error_category"] == "timeout"
        assert block["latency_ms"] > 100.0
        # Failed latency must not inflate the scheduling estimate past the
        # cycle budget and starve the supported block.
        assert owner._timing.estimate(
            spec, clock.monotonic()) < owner.config.cycle_budget_s
        clock.advance(1.1)
        second = owner.run_cycle()
        recovered = second["blocks"]["battery_current_limits"]
        assert recovered["outcome"] == "success"
        assert recovered["fresh"] is True
        assert recovered["raw_words"] == [266, 1333]
        assert transport.calls.count((0x0644, 2)) == 2
        assert owner._timing.estimate(
            spec, clock.monotonic()) < owner.config.cycle_budget_s
    finally:
        owner.close()


def test_snapshot_api_auth_read_only_and_on_demand_read(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    owner.run_cycle()
    api_token = tmp_path / "api.token"
    token_text = api_token.read_text()
    api = LocalAcquisitionApi(owner.config.api, owner).start()
    base = f"http://127.0.0.1:{api.port}"

    def get(path, token=None):
        req = urllib.request.Request(base + path)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=4) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        status, _ = get("/v1/snapshot")
        assert status == 401
        status, payload = get("/v1/snapshot", token=token_text)
        assert status == 200
        assert payload["read_only"] is True
        assert payload["blocks"]["ac"]["outcome"] == "success"
        status, _ = get("/v1/status", token=token_text)
        assert status == 200

        # On-demand diagnostic read queues to owner and preserves provenance.
        holder = {}

        def worker():
            req = urllib.request.Request(
                base + "/v1/read", method="POST",
                data=json.dumps({"request_id": "diag-1", "address": 0x06C4,
                                 "quantity": 8, "timeout_s": 2.0}).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {token_text}"})
            with urllib.request.urlopen(req, timeout=4) as response:
                holder["status"] = response.status
                holder["payload"] = json.loads(response.read())

        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not owner._pending:
            time.sleep(0.01)
        assert owner._pending
        assert owner.process_pending_read(deadline_mono=owner.clock() + 10.0) is True
        thread.join(3.0)
        result = holder["payload"]
        assert result["request_status"] == "success"
        assert result["request_id"] == "diag-1"
        assert result["raw_words"] == [0] * 8
        assert result["source"] == "local_acquisition"
        assert result["request_started_at"] and result["response_received_at"]
        assert result["provenance"]["gateway_channel"] == "inverter_1"

        # A write-like request is rejected and never transmitted.
        calls = len(transport.calls)
        req = urllib.request.Request(
            base + "/v1/read", method="POST",
            data=json.dumps({"address": 0x1187, "quantity": 6,
                             "function_code": 16}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token_text}"})
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=3)
        assert exc_info.value.code == 400
        assert len(transport.calls) == calls
        status, _ = get("/v1/status", token=token_text)
        # PUT is not allowed.
        req = urllib.request.Request(base + "/v1/snapshot", method="PUT")
        req.add_header("Authorization", f"Bearer {token_text}")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=3)
        assert exc_info.value.code == 405
    finally:
        api.stop()
        owner.close()


def test_controller_consumes_snapshot_without_gateway_polling(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    owner.run_cycle()
    gateway_calls = len(transport.calls)
    controller_config = load_controller_config(
        _write_controller_config(tmp_path, snapshot_port=18082))
    fake_client = _OwnerSnapshotClient(owner)
    snapshot_adapter = SnapshotReadClient(
        controller_config.snapshot, client=fake_client,
        clock=clock.monotonic, wall_clock=clock.wall)
    controller = ShadowController(
        controller_config, client=snapshot_adapter,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        report = controller.run_cycle()
        assert report["overall_status"] == "matches"
        assert report["configuration"]["status"] == "matches"
        assert report["configuration"]["actual"]["mode"] == 3
        assert report["configuration"]["actual"]["blo_w"] == 100
        assert report["acquisition"]["source"] == "snapshot"
        assert report["acquisition"]["snapshot"]["sequence"] == 1
        assert len(transport.calls) == gateway_calls  # no gateway polling
        block = report["evidence"]["blocks"]["passive_schedule"]
        assert block["source"] == "local_acquisition_snapshot"
        assert block["snapshot_sequence"] == 1
        assert block["request_started_at"] == \
            owner.snapshot()["blocks"]["passive_schedule"]["request_started_at"]
        assert block["provenance"]["source"] == "local_acquisition"
        # Snapshot staleness/recovery: missing update turns cannot_verify,
        # never substitutes old values; a fresh owner cycle recovers.
        clock.advance(26.0)
        stale = controller.run_cycle()
        assert stale["overall_status"] == "cannot_verify"
        assert stale["communication"]["state"] == "lost"
        assert stale["configuration"]["actual"]["mode"] is None
        clock.advance(1.0)
        owner.run_cycle()
        recovered = controller.run_cycle()
        assert recovered["overall_status"] == "matches"
        assert recovered["communication"]["state"] == "recovered"
        events = [e["event"] for e in controller.events(limit=100)["events"]]
        assert "communication_lost" in events and "communication_recovered" in events
    finally:
        controller.close()
        owner.close()


def test_monitor_shared_transport_shared_and_on_demand_provenance(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    snapshot = owner.run_cycle()
    calls_after_snapshot = len(transport.calls)
    fake = _FakeSnapshotClient(snapshot)
    shared = SharedSnapshotTransport(
        "127.0.0.1", port=18082, client=fake, expected_device_id="inverter_home",
        clock=clock.monotonic, wall_clock=clock.wall, snapshot_cache_ttl_s=0.0)
    # Shared block served from snapshot with original timestamps, no gateway read.
    words = shared.read_holding_registers(0x1187, 6)
    assert words == [0, 0, 0, 100, 0, 400]
    prov = shared.snapshot_provenance(0x1187, 6)
    assert prov["source"] == "local_acquisition_snapshot"
    assert prov["response_received_at"] == \
        snapshot["blocks"]["passive_schedule"]["response_received_at"]
    assert fake.fetch_count == 1
    assert fake.request_calls == []
    assert len(transport.calls) == calls_after_snapshot
    # Workstation-specific diagnostic block not in snapshot uses read-only proxy.
    fake.request_response = {
        "request_status": "success", "request_id": "r1", "address": 0x06C4,
        "quantity": 8, "raw_words": [1] * 8, "outcome": "success",
        "request_started_at": "2026-12-24T12:00:00+00:00",
        "response_received_at": "2026-12-24T12:00:00.050000+00:00",
        "latency_ms": 50.0, "source": "local_acquisition",
        "snapshot_sequence": 1,
        "provenance": {"source": "local_acquisition", "gateway_channel": "inverter_1"},
    }
    assert shared.read_holding_registers(0x06C4, 8) == [1] * 8
    assert fake.request_calls == [(0x06C4, 8, 4.0)]
    diag_prov = shared.snapshot_provenance(0x06C4, 8)
    assert diag_prov["source"] == "local_acquisition_on_demand"
    assert diag_prov["latency_ms"] == 50.0
    # Stale snapshot block is explicit and does not fall back to a duplicate read.
    stale_snapshot = json.loads(json.dumps(snapshot))
    stale_snapshot["blocks"]["pv"]["outcome"] = "stale"
    stale_snapshot["blocks"]["pv"]["fresh"] = False
    stale_snapshot["blocks"]["pv"]["raw_words"] = None
    fake.snapshot = stale_snapshot
    clock.advance(0.1)
    with pytest.raises(SharedSnapshotTransportError) as exc_info:
        shared.read_holding_registers(0x0584, 6)
    assert exc_info.value.category == "snapshot_stale"
    assert len(fake.request_calls) == 1
    shared.disconnect()


def test_monitor_acquire_cycle_preserves_snapshot_timestamps_and_history(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    snapshot = owner.run_cycle()
    fake = _FakeSnapshotClient(snapshot)
    shared = SharedSnapshotTransport(
        "127.0.0.1", port=18082, client=fake, expected_device_id="inverter_home",
        clock=clock.monotonic, wall_clock=clock.wall, snapshot_cache_ttl_s=0.0)
    token = tmp_path / "snapshot.token"
    token.write_text("api-token")
    token.chmod(0o600)
    device = Device(
        id="inverter_home", name="ARI synthetic", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=str(token),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        poll_interval=1.0)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    store = Store(tmp_path / "history.sqlite")

    class _GateStub:
        def begin_request(self):
            return None

        def end_request(self):
            return None

    from ari_sofar.acquisition_control import GatedTransport
    gated = GatedTransport(_GateStub(), shared)
    try:
        cycle_id, blocks, overrun = acquire_cycle(device, gated, catalogue, store)
        assert len(blocks) >= 8
        assert all(block.outcome == "success" for block in blocks)
        assert overrun is False
        stored = store.db.execute(
            "SELECT name, request_started_at, response_received_at, raw_words_json "
            "FROM blocks WHERE cycle_id=? ORDER BY name", (cycle_id,)).fetchall()
        by_name = {row[0]: row for row in stored}
        for name in ("ac", "pv", "battery", "load_mask"):
            snapshot_block = snapshot["blocks"][name]
            row = by_name[name]
            assert row[1] == snapshot_block["request_started_at"]
            assert row[2] == snapshot_block["response_received_at"]
            assert json.loads(row[3]) == snapshot_block["raw_words"]
        measurement = store.db.execute(
            "SELECT value, unit, raw_words_json FROM measurements "
            "WHERE cycle_id=? AND name='battery1_power'", (cycle_id,)).fetchone()
        assert measurement[0] == 100.0
        assert measurement[1] == "W"
        assert json.loads(measurement[2]) == [10]
        # All shared reads came from one snapshot fetch, no duplicate requests.
        assert fake.fetch_count >= 1
        assert fake.request_calls == []
    finally:
        store.close()
        shared.disconnect()
        owner.close()


def test_loopback_api_controller_end_to_end_workstation_absence_reconnect(tmp_path):
    from dataclasses import replace as dc_replace
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    owner.run_cycle()
    api_config = dc_replace(owner.config.api, port=0)
    api = LocalAcquisitionApi(api_config, owner).start()
    port = api.port
    controller_config = load_controller_config(
        _write_controller_config(tmp_path, snapshot_port=port))
    controller = ShadowController(
        controller_config, clock=clock.monotonic, wall_clock=clock.wall)
    try:
        first = controller.run_cycle()
        assert first["overall_status"] == "matches"
        assert first["acquisition"]["source"] == "snapshot"
        assert first["acquisition"]["snapshot"]["sequence"] == 1
        # Simulate workstation/snapshot API/network absence: owner continues
        # locally without any consumer connected.
        api.stop()
        for _ in range(2):
            clock.advance(1.0)
            owner.run_cycle()
        assert owner.sequence == 3
        assert owner.status()["communication_outcome"] == "success"
        clock.advance(1.0)
        lost = controller.run_cycle()
        assert lost["overall_status"] == "cannot_verify"
        assert lost["communication"]["state"] == "lost"
        # Reconnect a fresh API at the same endpoint; controller recovers from
        # the latest local snapshot without any gateway duplicate polling.
        api = LocalAcquisitionApi(
            dc_replace(api_config, port=port), owner).start()
        clock.advance(1.0)
        recovered = controller.run_cycle()
        assert recovered["overall_status"] == "matches"
        assert recovered["communication"]["state"] == "recovered"
        assert recovered["acquisition"]["snapshot"]["sequence"] == 3
    finally:
        controller.close()
        api.stop()
        owner.close()


def test_shared_snapshot_config_selectable_and_direct_rollback(tmp_path):
    token = tmp_path / "token"
    token.write_text("api-token")
    token.chmod(0o600)
    gateway_token = tmp_path / "gateway.token"
    gateway_token.write_text("read-token")
    gateway_token.chmod(0o600)
    config = tmp_path / "monitor.toml"
    body = f'''database = "{tmp_path / 'db.sqlite'}"
catalogue = "{ROOT / 'registers/sofar_hyd_g3.toml'}"

[[devices]]
id = "inverter_home"
name = "ARI"
transport = "shared_snapshot"
address = "127.0.0.1"
port = 18082
token_file = "{token}"
use_tls = false
enabled = false
'''
    config.write_text(body)
    settings = load_settings(config)
    assert not settings.invalid_devices
    device = settings.devices[0]
    assert device.transport == "shared_snapshot"
    assert device.port == 18082
    # Build validation only (no connection opened) for ARI.
    device = replace(device, enabled=True)
    built = build_transport(device)
    assert isinstance(built, SharedSnapshotTransport)
    built.disconnect()
    # Direct gateway rollback remains explicitly selectable and unchanged.
    rolled = replace(
        device, transport="remote_rtu", address="127.0.0.1", port=18080,
        gateway_channel="inverter_1", token_file=str(gateway_token),
        use_tls=False)
    built_direct = build_transport(rolled)
    assert built_direct.__class__.__name__ == "RemoteRtuTransport"
    built_direct.disconnect()
    # The same shared snapshot contract is selectable for Labor; the
    # transport retains the expected device identity for snapshot validation.
    labor = replace(device, id="inverter_lab")
    built_labor = build_transport(labor)
    assert isinstance(built_labor, SharedSnapshotTransport)
    assert built_labor.expected_device_id == "inverter_lab"
    built_labor.disconnect()


def _u32_words(*values: int) -> list[int]:
    words: list[int] = []
    for value in values:
        raw = value & 0xFFFFFFFF
        words.extend([(raw >> 16) & 0xFFFF, raw & 0xFFFF])
    return words


def test_local_recorder_persists_snapshot_measurements_without_extra_requests(
        tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        calls_before = len(transport.calls)
        snapshot = owner.run_cycle()
        calls_after = len(transport.calls)
        assert calls_after > calls_before
        # Recording is solely a consumer of the already-acquired snapshot.
        history = owner.history(
            start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=10)).isoformat(),
            channels=[
                "battery1_voltage", "battery1_current", "battery1_power",
                "battery1_soc", "bms_soc", "bms_realtime_capacity",
                "pv1_power", "pcc_active_power_total",
                "inverter_active_power_total", "load_active_power_total",
            ],
            limit=100,
        )
        assert history["contract"] == HISTORY_CONTRACT
        assert history["read_only"] is True
        assert history["physical_write_capability"] is False
        by_name = {row["name"]: row for row in history["samples"]}
        assert by_name["battery1_voltage"]["value"] == 400.0
        assert by_name["battery1_current"]["value"] == 0.26
        assert by_name["battery1_power"]["value"] == 100.0
        assert by_name["battery1_soc"]["value"] == 70.0
        assert by_name["bms_soc"]["value"] == 70.0
        assert by_name["bms_realtime_capacity"]["value"] == 70.0
        assert by_name["pv1_power"]["value"] == 0.0
        assert by_name["load_active_power_total"]["value"] == 0.0
        assert by_name["battery1_power"]["quality"] == "fresh_success"
        assert by_name["battery1_power"]["fresh"] is True
        assert by_name["battery1_power"]["outcome"] == "success"
        assert by_name["battery1_power"]["recorded_at"] == \
            snapshot["generated_at"]
        assert by_name["battery1_power"]["response_received_at"] == \
            snapshot["blocks"]["battery"]["response_received_at"]
        assert by_name["battery1_power"]["sequence"] == snapshot["sequence"]
        # No duplicate slow-block rows within one cycle; one row per channel.
        assert len([r for r in history["samples"]
                    if r["name"] == "battery1_power"]) == 1
        # A second cycle adds new rows, still with no recorder transport.
        calls_before_second = len(transport.calls)
        clock.advance(1.0)
        owner.run_cycle()
        assert len(transport.calls) > calls_before_second
        history2 = owner.history(
            start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=10)).isoformat(),
            channels=["battery1_power"], limit=10)
        assert [r["value"] for r in history2["samples"]] == [100.0, 100.0]
        assert history2["samples"][0]["measurement_id"] < \
            history2["samples"][1]["measurement_id"]
        status = owner.status()["recording"]
        assert status["enabled"] is True
        assert status["additional_modbus_requests"] is False
        assert status["measurement_rows"] >= 10
        assert status["last_error"] is None
    finally:
        owner.close()


def test_local_recorder_energy_counters_quality_and_stale_missingness(tmp_path):
    clock = FakeClock()
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        energy_raw = _u32_words(1, 550, 2, 331, 5, 132, 0, 70,
                                2, 304, 0, 25)
        snapshot = {
            "device_id": "inverter_home",
            "sequence": 1,
            "generated_at": clock.wall().isoformat(),
            "cycle_started_at": clock.wall().isoformat(),
            "cycle_completed_at": clock.wall().isoformat(),
            "communication_outcome": "success",
            "overrun": False,
            "paused_for_ownership": False,
            "config_digest": "digest",
            "gateway": {"gateway_session_id": "session"},
            "blocks": {
                "energy_statistics": {
                    "name": "energy_statistics", "address": 0x0684,
                    "count": 24, "outcome": "success", "fresh": True,
                    "raw_words": energy_raw,
                    "request_started_at": clock.wall().isoformat(),
                    "response_received_at": clock.wall().isoformat(),
                    "observed_sequence": 1,
                },
                "battery": {
                    "name": "battery", "address": 0x0604, "count": 6,
                    "outcome": "stale", "fresh": False, "raw_words": None,
                    "request_started_at": None, "response_received_at": None,
                    "error_category": None, "error": None,
                    "observed_sequence": 1,
                },
            },
        }
        recorder.record_snapshot(snapshot)
        start = clock.wall().isoformat()
        end = (clock.wall() + timedelta(seconds=1)).isoformat()
        history = recorder.query_history(
            start=start, end=end, channels=[
                "battery_charge_total_lifetime", "battery_charge_daily",
                "battery_discharge_total_lifetime", "grid_purchase_total",
                "pv_energy_total", "battery1_power",
            ], limit=100)
        by_name = {r["name"]: r for r in history["samples"]}
        assert by_name["battery_charge_total_lifetime"]["value"] == pytest.approx(30.4)
        assert by_name["battery_charge_daily"]["value"] == pytest.approx(0.02)
        assert by_name["battery_discharge_total_lifetime"]["value"] == pytest.approx(2.5)
        assert by_name["grid_purchase_total"]["value"] == pytest.approx(13.2)
        assert by_name["pv_energy_total"]["value"] == pytest.approx(55.0)
        assert by_name["battery_charge_total_lifetime"]["quality"] == "fresh_success"
        # Stale blocks record explicit missingness, never fabricated values.
        assert by_name["battery1_power"]["value"] is None
        assert by_name["battery1_power"]["quality"] == "stale"
        assert by_name["battery1_power"]["fresh"] is False
        assert by_name["battery1_power"]["outcome"] == "stale"
    finally:
        recorder.close()


def test_local_recorder_on_demand_energy_and_retention_bounds(tmp_path):
    clock = FakeClock()
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        retention_hours=1.0, max_rows=12, prune_interval_s=1.0,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        # Existing Workstation on-demand energy read is tapped, not re-issued.
        result = {
            "request_status": "success", "address": 0x0684, "quantity": 24,
            "raw_words": _u32_words(0, 550, 0, 331, 0, 132, 0, 70,
                                    0, 304, 0, 25),
            "request_started_at": clock.wall().isoformat(),
            "response_received_at": clock.wall().isoformat(),
            "latency_ms": 50.0, "snapshot_sequence": 1,
            "provenance": {"config_digest": "digest"},
        }
        recorder.record_on_demand_result(result)
        history = recorder.query_history(
            start=clock.wall().isoformat(),
            end=(clock.wall() + timedelta(seconds=1)).isoformat(),
            channels=["battery_charge_total_lifetime"], limit=10)
        assert history["samples"][0]["value"] == pytest.approx(30.4)
        # Advance beyond retention; new recording prunes old evidence.
        clock.advance(4000.0)
        recorder.record_on_demand_result({
            **result,
            "request_started_at": clock.wall().isoformat(),
            "response_received_at": clock.wall().isoformat(),
        })
        status = recorder.status()
        assert status["measurement_rows"] <= 12
        old = recorder.query_history(
            start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=10)).isoformat(),
            channels=["battery_charge_total_lifetime"], limit=10)
        assert old["samples"] == []
        recent = recorder.query_history(
            start=(clock.wall() - timedelta(seconds=1)).isoformat(),
            end=(clock.wall() + timedelta(seconds=1)).isoformat(),
            channels=["battery_charge_total_lifetime"], limit=10)
        assert recent["samples"][0]["value"] == pytest.approx(30.4)
        assert recorder.path.stat().st_mode & 0o777 == 0o600
        with pytest.raises(ValueError):
            recorder.query_history(channels=["nonexistent_channel"])
        with pytest.raises(ValueError):
            recorder.query_history(limit=5001)
    finally:
        recorder.close()


def test_local_recorder_derived_energy_counters_do_not_bridge_gaps(tmp_path):
    clock = FakeClock()
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        def snapshot(sequence, battery_fresh=True):
            battery = {
                "name": "battery", "address": 0x0604, "count": 6,
                "outcome": "success" if battery_fresh else "stale",
                "fresh": battery_fresh,
                "raw_words": [4000, 26, 10, 7, 65, 100] if battery_fresh else None,
                "request_started_at": clock.wall().isoformat() if battery_fresh else None,
                "response_received_at": clock.wall().isoformat() if battery_fresh else None,
                "observed_sequence": sequence,
            }
            return {
                "device_id": "inverter_home", "sequence": sequence,
                "generated_at": clock.wall().isoformat(),
                "cycle_started_at": clock.wall().isoformat(),
                "cycle_completed_at": clock.wall().isoformat(),
                "communication_outcome": "success", "overrun": False,
                "paused_for_ownership": False, "config_digest": "digest",
                "gateway": {"gateway_session_id": "session"},
                "blocks": {"battery": battery},
            }
        recorder.record_snapshot(snapshot(1))
        clock.advance(1.0)
        recorder.record_snapshot(snapshot(2))
        # 100 W over 1 s = 0.027777... Wh accumulated in state, not yet emitted.
        clock.advance(60.0)
        recorder.record_snapshot(snapshot(3, battery_fresh=False))
        history = recorder.query_history(
            start=clock.base.isoformat(),
            end=(clock.wall() + timedelta(seconds=1)).isoformat(),
            channels=["integrated_battery_charge_wh",
                      "integrated_battery_net_wh"], limit=20)
        by_name = {row["name"]: row for row in history["samples"]}
        assert by_name["integrated_battery_charge_wh"]["value"] == pytest.approx(
            100.0 / 3600.0)
        assert by_name["integrated_battery_net_wh"]["value"] == pytest.approx(
            100.0 / 3600.0)
        assert by_name["integrated_battery_charge_wh"]["quality"] == \
            "derived_integration"
        assert by_name["integrated_battery_charge_wh"]["source"] == \
            "local_acquisition_integration"
        # The 60 s missing-block interval is not bridged on the next fresh cycle.
        clock.advance(100.0)
        recorder.record_snapshot(snapshot(4, battery_fresh=True))
        clock.advance(60.0)
        recorder.record_snapshot(snapshot(5, battery_fresh=True))
        history2 = recorder.query_history(
            start=clock.base.isoformat(),
            end=(clock.wall() + timedelta(seconds=1)).isoformat(),
            channels=["integrated_battery_charge_wh"], limit=20)
        assert history2["samples"][-1]["value"] == pytest.approx(100.0 / 3600.0)
    finally:
        recorder.close()


def test_local_history_api_auth_pagination_and_client(tmp_path):
    from dataclasses import replace as dc_replace
    from ari_sofar.local_acquisition.client import SnapshotClient

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    token_text = (tmp_path / "api.token").read_text()
    api = LocalAcquisitionApi(dc_replace(owner.config.api, port=0), owner).start()
    base = f"http://127.0.0.1:{api.port}"

    def get(path, token=None):
        req = urllib.request.Request(base + path)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=4) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        owner.run_cycle()
        clock.advance(1.0)
        owner.run_cycle()
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=10)).isoformat()
        status, _ = get(f"/v1/history?start={start}&end={end}")
        assert status == 401
        status, page = get(
            f"/v1/history?start={start}&end={end}&channel=battery1_power&limit=1",
            token=token_text)
        assert status == 200
        assert page["contract"] == HISTORY_CONTRACT
        assert page["count"] == 1 and page["has_more"] is True
        assert page["samples"][0]["value"] == 100.0
        status, page2 = get(
            f"/v1/history?start={start}&end={end}&channel=battery1_power"
            f"&limit=10&after={page['next_after']}", token=token_text)
        assert status == 200
        assert page2["count"] == 1 and page2["has_more"] is False
        assert page2["samples"][0]["measurement_id"] > \
            page["samples"][0]["measurement_id"]
        status, error = get(
            f"/v1/history?start={start}&end={end}&channel=unknown",
            token=token_text)
        assert status == 400 and error["error"] == "invalid_history_query"
        status, error = get(
            f"/v1/history?start={start}&end={start}&limit=5001",
            token=token_text)
        assert status == 400
        # Viewer-side client contract + include_raw.
        client = SnapshotClient("127.0.0.1", port=api.port, token=token_text)
        try:
            result = client.fetch_history(
                start=start, end=end, channels=["battery1_power"],
                limit=10, include_raw=True)
            assert result["samples"][0]["raw_words"] == [4000, 26, 10, 7, 70, 99]
            assert result["samples"][0]["quality"] == "fresh_success"
            events = client.fetch_events(limit=10)
            assert events["contract"] == "ari_sofar_local_acquisition_snapshot_v1"
            assert events["read_only"] is True
            assert events["events"]
            assert events["events"][0]["event"] == "local_acquisition_started"
        finally:
            client.close()
    finally:
        api.stop()
        owner.close()


def test_viewer_local_history_route_retrieves_omarchy_history(tmp_path):
    import asyncio
    import urllib.parse
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface, Device, Settings
    from ari_sofar.storage import Store
    from ari_sofar.web.application import create_app
    from dataclasses import replace as dc_replace

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(dc_replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    db = tmp_path / "viewer.sqlite"
    Store(db).close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(database=str(db), catalogue_path=str(
        ROOT / "registers/sofar_hyd_g3.toml"), devices=(device,),
        retention_hours=6)
    try:
        owner.run_cycle()
        clock.advance(1.0)
        owner.run_cycle()
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=10)).isoformat()
        query = urllib.parse.urlencode({
            "start": start, "end": end, "channel": "battery1_power",
            "limit": 10,
        })
        async def check():
            app = create_app(settings, {"inverter_home": catalogue}, str(db),
                             start_workers=False)
            async with TestClient(TestServer(app)) as client:
                response = await client.get(
                    f"/api/v1/devices/inverter_home/local-history?{query}")
                assert response.status == 200
                payload = await response.json()
                assert payload["online"] is True
                assert payload["contract"] == HISTORY_CONTRACT
                assert [s["value"] for s in payload["samples"]] == [100.0, 100.0]
                assert payload["viewer_source"] == "local_acquisition_history"
        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_local_owner_cycle_yields_when_manual_lease_races_after_read(
        tmp_path, monkeypatch):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    owner.run_cycle()
    calls_before = len(transport.calls)
    original_state = owner.ownership.ensure_local_state
    external = AcquisitionOwnership(
        owner.ownership.path, wall_clock=clock.wall)

    def raced_state(*args, **kwargs):
        lease, allowed, signature = original_state(*args, **kwargs)
        external.acquire(MANUAL_CONTROL, "operator", ttl_s=30.0,
                         reason="synthetic concurrent handover")
        return lease, allowed, signature

    monkeypatch.setattr(owner.ownership, "ensure_local_state", raced_state)
    clock.advance(1.0)
    snapshot = owner.run_cycle()
    assert snapshot["paused_for_ownership"] is True
    assert snapshot["communication_outcome"] == "paused_for_ownership"
    assert len(transport.calls) == calls_before
    owner.close()


def test_local_owner_partial_fault_mask_publishes_supported_prefix(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    transport.words[0x0400] = 16383
    transport.words[0x0401] = 65473
    transport.words[0x0402] = 1409
    transport.words[0x0403] = 65535
    owner, _ = _owner(
        tmp_path, transport, clock, pcu_enabled=False,
        max_control_blocks_per_cycle=8)
    try:
        owner.run_cycle()
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        parent = snapshot["blocks"]["fault_words_1_18"]
        assert parent["outcome"] == "unsupported_by_mask"
        assert parent["raw_words"] is None
        child = snapshot["blocks"]["fault_words_1_18_0405"]
        assert child["address"] == 0x0405
        assert child["count"] == 12
        assert child["outcome"] == "success"
        assert child["fresh"] is True
        assert child["raw_words"] == [0] * 12
        assert not any(
            address in range(0x0411, 0x0417)
            for address, _count in transport.calls)
        assert (0x0405, 12) in transport.calls
    finally:
        owner.close()


def test_local_owner_prioritises_state_and_dc_bus_before_control_backlog(
        tmp_path):
    from ari_sofar.local_acquisition.plan import spec_for_range

    clock = FakeClock()
    transport = FakeReadTransport()

    def on_read(address, quantity):
        spec = spec_for_range(address, quantity)
        name = spec.name if spec is not None else ""
        if name in ("state", "dc_bus_voltage"):
            clock.advance(0.01)
        elif name in ("ac", "pv", "battery", "load_mask", "load_total",
                      "load_l1", "load_l2", "load_l3"):
            clock.advance(PHASE3A_MEASURED_LATENCY_S.get(name, 0.05))
        else:
            clock.advance(0.01)

    transport.on_read = on_read
    owner, _ = _owner(
        tmp_path, transport, clock, pcu_enabled=False,
        state_interval_s=1.0, dc_bus_interval_s=1.0,
        mode_interval_s=5.0, battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0,
        max_control_blocks_per_cycle=3)
    try:
        snapshots = []
        for _ in range(18):
            started = clock.now
            snapshots.append(owner.run_cycle())
            remaining = owner.config.poll_interval_s - (clock.now - started)
            if remaining > 0:
                clock.advance(remaining)
        # Initial mask/mask-cache warmup may defer the first state/DC reads;
        # thereafter mandatory freshness reads must not be starved by overdue
        # control blocks.
        for snapshot in snapshots[4:]:
            for name in ("state", "dc_bus_voltage"):
                block = snapshot["blocks"][name]
                assert block["outcome"] == "success", (name, block)
                assert block["fresh"] is True, (name, block)
        state_spec = owner._public_block(
            ALL_SPECS[[spec.name for spec in ALL_SPECS].index("state")],
            clock.monotonic())
        assert state_spec["max_age_s"] >= 3.0
    finally:
        owner.close()


def test_timing_estimator_robust_to_single_slow_success(tmp_path):
    from ari_sofar.local_acquisition.plan import SPEC_BY_NAME, TimingEstimator

    spec = SPEC_BY_NAME["bms_alarms"]
    estimator = TimingEstimator()
    for index in range(9):
        estimator.record(spec, 62.0, now=float(index))
    estimator.record(spec, 269.0, now=10.0)
    robust = estimator.estimate(spec, now=10.0)
    assert abs(robust - 0.062) < 1e-6
    assert robust < 0.1

    single = TimingEstimator()
    single.record(spec, 269.0, now=0.0)
    assert single.estimate(spec, now=0.0) <= 0.08 + 1e-9

    repeated = TimingEstimator()
    for index in range(3):
        repeated.record(spec, 269.0, now=float(index))
    assert repeated.estimate(spec, now=3.0) >= 0.25


def test_single_269ms_success_does_not_starve_mandatory_bms_alarms(tmp_path):
    """Reproduce the verified overnight 269 ms successful-read incident."""
    from ari_sofar.local_acquisition.plan import spec_for_range

    clock = FakeClock()
    transport = FakeReadTransport()
    latencies = dict(PHASE3A_MEASURED_LATENCY_S)
    latencies["bms_alarms"] = 0.062
    slow = {"done": False}
    read_times: list[float] = []

    def on_read(address, quantity):
        spec = spec_for_range(address, quantity)
        name = spec.name if spec is not None else ""
        if (address, quantity) == (0x9016, 2):
            read_times.append(clock.now)
            if len(read_times) >= 4 and not slow["done"]:
                slow["done"] = True
                clock.advance(0.269)
                return
            clock.advance(0.062)
            return
        clock.advance(latencies.get(name, 0.055))

    transport.on_read = on_read
    owner, _ = _owner(
        tmp_path, transport, clock,
        poll_interval_s=1.0, cycle_budget_s=0.90,
        max_control_blocks_per_cycle=3,
        state_interval_s=3.0, dc_bus_interval_s=3.0,
        mode_interval_s=5.0, battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0,
        mask_refresh_s=300.0, snapshot_max_age_s=3.0)
    try:
        next_target = 0.0
        acquired = False
        stale_after_slow = False
        max_duration = 0.0
        for cycle in range(130):
            if clock.now < next_target:
                clock.advance(next_target - clock.now)
            started = clock.now
            snapshot = owner.run_cycle()
            max_duration = max(max_duration, clock.now - started)
            block = snapshot["blocks"]["bms_alarms"]
            if block["outcome"] == "success" and block["fresh"]:
                acquired = True
            elif slow["done"] and acquired:
                stale_after_slow = True
            assert snapshot["scheduling"]["last_control_blocks"] <= 3
            next_target = started + owner.config.poll_interval_s
        assert slow["done"] is True
        assert acquired is True
        assert not stale_after_slow
        gaps = [later - earlier
                for earlier, later in zip(read_times, read_times[1:])]
        assert gaps and max(gaps) <= 10.0
        assert owner._timing.estimate(
            ALL_SPECS[[spec.name for spec in ALL_SPECS].index("bms_alarms")],
            clock.monotonic()) < 0.1
        # Bounded acquisition cycle timing despite the one 269 ms success.
        assert max_duration <= owner.config.poll_interval_s + 0.25
    finally:
        owner.close()


def test_mandatory_protection_deadline_priority_survives_inflated_estimate(
        tmp_path):
    from ari_sofar.local_acquisition.plan import (
        SPEC_BY_NAME, spec_for_range,
    )

    clock = FakeClock()
    transport = FakeReadTransport()

    class _InflatedProtectionTiming:
        def estimate(self, spec, now=None):
            if spec.name == "bms_alarms":
                return 0.50
            return PHASE3A_MEASURED_LATENCY_S.get(spec.name, 0.055)

        def estimate_range(self, address, count, now=None):
            return 0.060

        def record(self, spec, latency_ms, now=None):
            return None

    def on_read(address, quantity):
        spec = spec_for_range(address, quantity)
        name = spec.name if spec is not None else ""
        clock.advance(0.062 if (address, quantity) == (0x9016, 2)
                      else PHASE3A_MEASURED_LATENCY_S.get(name, 0.055))

    transport.on_read = on_read
    owner, _ = _owner(
        tmp_path, transport, clock,
        poll_interval_s=1.0, cycle_budget_s=0.90,
        max_control_blocks_per_cycle=3,
        state_interval_s=3.0, dc_bus_interval_s=3.0,
        mode_interval_s=5.0, battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0,
        mask_refresh_s=300.0, snapshot_max_age_s=3.0)
    owner._timing = _InflatedProtectionTiming()
    bms_spec = SPEC_BY_NAME["bms_alarms"]
    try:
        next_target = 0.0
        acquired = False
        for cycle in range(60):
            if clock.now < next_target:
                clock.advance(next_target - clock.now)
            started = clock.now
            snapshot = owner.run_cycle()
            block = snapshot["blocks"]["bms_alarms"]
            if block["outcome"] == "success" and block["fresh"]:
                acquired = True
            elif acquired:
                raise AssertionError((cycle, block))
            if acquired:
                assert block["outcome"] == "success", (cycle, block)
                assert block["fresh"] is True, (cycle, block)
                assert block["age_s"] <= owner._block_max_age_s(bms_spec)
            next_target = started + owner.config.poll_interval_s
        assert acquired is True
    finally:
        owner.close()


def test_genuinely_failed_protection_read_is_not_concealed(tmp_path):
    class FailingAlarmsTransport(FakeReadTransport):
        def read_holding_registers(self, address, quantity):
            if (address, quantity) == (0x9016, 2):
                self.calls.append((address, quantity))
                raise TimeoutError("synthetic bms_alarms timeout")
            return super().read_holding_registers(address, quantity)

    clock = FakeClock()
    transport = FailingAlarmsTransport()
    owner, _ = _owner(
        tmp_path, transport, clock,
        poll_interval_s=1.0, cycle_budget_s=0.90,
        max_control_blocks_per_cycle=3,
        state_interval_s=3.0, dc_bus_interval_s=3.0,
        mode_interval_s=5.0, battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0,
        mask_refresh_s=300.0, snapshot_max_age_s=3.0)
    try:
        next_target = 0.0
        seen = None
        for _ in range(10):
            if clock.now < next_target:
                clock.advance(next_target - clock.now)
            started = clock.now
            snapshot = owner.run_cycle()
            block = snapshot["blocks"]["bms_alarms"]
            if block["outcome"] != "not_acquired":
                seen = block
                break
            next_target = started + owner.config.poll_interval_s
        assert seen is not None
        assert seen["outcome"] == "communication_error"
        assert seen["fresh"] is False
        assert seen["raw_words"] is None
        assert seen["error_category"] == "timeout"
    finally:
        owner.close()
