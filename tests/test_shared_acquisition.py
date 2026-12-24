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
from ari_sofar.local_acquisition.plan import (
    ALL_SPECS, ESSENTIAL_SPECS, PHASE3A_MEASURED_LATENCY_S,
)
from ari_sofar.storage import Store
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
    for base in (0x0400, 0x0640, 0x1100, 0x1180, 0x9000, 0x0500):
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


def _owner(tmp_path, transport=None, clock=None, **overrides):
    config = load_local_acquisition_config(_write_local_config(tmp_path, **overrides))
    clock = clock or FakeClock()
    return LocalAcquisitionOwner(config, transport=transport or FakeReadTransport(),
                                 clock=clock.monotonic, wall_clock=clock.wall), clock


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
    snapshot_example = load_controller_config(
        ROOT / "config.ems-controller.snapshot.example.toml")
    assert snapshot_example.source == "snapshot"
    assert snapshot_example.snapshot is not None
    assert snapshot_example.freshness_max_age_s == 15.0
    with pytest.raises(ValueError):
        load_controller_config(ROOT / "config.local-acquisition.example.toml")


def test_local_owner_snapshot_contract_provenance_and_no_write(tmp_path):
    transport = FakeReadTransport()
    owner, clock = _owner(tmp_path, transport)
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
    assert block["outcome"] == "communication_error"
    assert block["raw_words"] is None
    assert block["error_category"] == "timeout"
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
    # Shared snapshot is ARI-only; Labor remains rejected.
    labor = replace(device, id="inverter_lab")
    with pytest.raises(Exception):
        build_transport(labor)
