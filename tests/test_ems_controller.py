"""Focused synthetic tests for the read-only shadow EMS controller.

No test opens a real serial port, production gateway, monitor database or
Viewer.  The single loopback gateway test uses the existing fake-serial gateway
fixture with an isolated temporary token and state directory.  All controller
writes are forbidden by test doubles and static AST checks.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.ems_controller.config import (
    ApiConfig, ControllerConfigError, FIXED_PASSIVE, SnapshotSourceConfig,
    load_controller_config,
)
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.events import EventLog
from ari_sofar.ems_controller.snapshot_client import SnapshotReadClient
from ari_sofar.local_acquisition.client import SnapshotClientError

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "src/ari_sofar/ems_controller"


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.base = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)

    def monotonic(self):
        return self.now

    def wall(self):
        return self.base + timedelta(seconds=self.now)

    def advance(self, seconds):
        self.now += seconds


class ReadOnlyFakeTransport:
    """Records FC03 reads; any write method call is a test failure."""

    def __init__(self, words=None, *, fail_all=False, fail_addresses=None):
        self.words = dict(DEFAULT_WORDS)
        if words:
            self.words.update(words)
        self.fail_all = fail_all
        self.fail_addresses = set(fail_addresses or ())
        self.calls = []
        self.disconnected = False

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if self.fail_all or address in self.fail_addresses:
            raise TimeoutError(f"synthetic timeout at {address:#06x}")
        return [self.words.get(address + offset, 0)
                for offset in range(count)]

    def write_holding_register(self, *args, **kwargs):
        raise AssertionError("shadow controller must never write a register")

    def write_multiple_registers(self, *args, **kwargs):
        raise AssertionError("shadow controller must never write registers")

    def disconnect(self):
        self.disconnected = True


def _mask_words(base: int, supported: set[int] | None = None) -> list[int]:
    addresses = set(supported) if supported is not None else {
        base + offset for offset in range(64)}
    addresses.update(base + offset for offset in range(4))  # self bits
    value = 0
    for offset in range(64):
        if base + offset in addresses:
            value |= 1 << offset
    return [(value >> (16 * (3 - index))) & 0xFFFF for index in range(4)]


def _i32(value: int) -> tuple[int, int]:
    raw = value & 0xFFFFFFFF
    return (raw >> 16) & 0xFFFF, raw & 0xFFFF


def _default_words() -> dict[int, int]:
    words: dict[int, int] = {}
    for base in (0x0400, 0x0640, 0x1100, 0x1180, 0x9000):
        for index, word in enumerate(_mask_words(base)):
            words[base + index] = word
    words[0x1110] = 3  # Passive
    words[0x1184] = 0  # timeout disabled
    words[0x1185] = 0  # action 0
    g_hi, g_lo = _i32(0)
    words[0x1187], words[0x1188] = g_hi, g_lo
    b_hi, b_lo = _i32(100)
    words[0x1189], words[0x118A] = b_hi, b_lo
    u_hi, u_lo = _i32(400)
    words[0x118B], words[0x118C] = u_hi, u_lo
    words.update({
        0x0404: 2,  # grid-connected operating state
        0x0604: 4000, 0x0605: 26, 0x0606: 10,
        0x0607: 7, 0x0608: 70, 0x0609: 99,
        0x9012: 70, 0x9013: 99, 0x9014: 0, 0x9015: 0,
        0x900E: 70, 0x900F: 4000, 0x9010: 26, 0x9011: 70,
        0x9016: 0, 0x9017: 0, 0x900B: 10033,
        0x0644: 266, 0x0645: 1333,
    })
    return words


DEFAULT_WORDS = _default_words()


def _write_config(tmp_path: Path, *, port: int = 8080, **overrides) -> Path:
    token = tmp_path / "gateway.token"
    if not token.exists():
        token.write_text("read-only-token")
        token.chmod(0o600)
    state = tmp_path / "state"
    lines = [
        "enabled = true",
        'device_id = "inverter_home"',
        'profile = "fixed_passive"',
        "poll_interval_s = 5.0",
        "freshness_max_age_s = 15.0",
        "mask_refresh_s = 300.0",
        "mask_max_age_s = 360.0",
        "comm_backoff_s = [1.0, 2.0, 5.0, 10.0, 30.0]",
        "state_persist_interval_s = 60.0",
        f'state_dir = "{state}"',
        "[desired]",
        "mode = 3", "gdes_w = 0", "blo_w = 100", "bup_w = 400",
        "timeout_s = 0", "timeout_action = 0",
        "[gateway]",
        'address = "127.0.0.1"',
        f"port = {port}",
        'channel = "inverter_1"',
        "slave_id = 1",
        f'token_file = "{token}"',
        "use_tls = false",
        "network_timeout_s = 4.0",
        "[api]",
        "enabled = false",
        'bind_address = "127.0.0.1"',
        "port = 18090",
        f'token_file = "{tmp_path / "api.token"}"',
        "[event_log]",
        "max_bytes = 1048576",
        "max_files = 4",
        "fsync = false",
    ]
    for key, value in overrides.items():
        rendered = json.dumps(value) if isinstance(value, (str, list)) else str(value).lower() if isinstance(value, bool) else str(value)
        lines = [line for line in lines
                 if not line.startswith(f"{key} =")]
        lines.append(f"{key} = {rendered}")
    path = tmp_path / "controller.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _controller(tmp_path: Path, transport=None, clock=None, *,
                port: int = 8080):
    config = load_controller_config(_write_config(tmp_path, port=port))
    clock = clock or FakeClock()
    return ShadowController(
        config, transport=transport or ReadOnlyFakeTransport(),
        clock=clock.monotonic, wall_clock=clock.wall), clock


def test_config_example_defaults_validation_and_no_command_credentials():
    example = load_controller_config(ROOT / "config.ems-controller.example.toml")
    assert example.enabled is False
    assert example.profile == "fixed_passive"
    assert example.desired == FIXED_PASSIVE
    assert example.gateway.address == "127.0.0.1"
    assert example.api.bind_address == "127.0.0.1"
    assert example.public_dict()["shadow_only"] is True
    assert example.public_dict()["physical_write_capability"] is False
    assert example.public_dict()["command_credentials_configured"] is False
    assert "command_token" not in json.dumps(example.public_dict())

    assert example.desired["mode"] == 3
    assert example.desired["blo_w"] == 100
    assert example.execution.recovery_retry_interval_s == 10.0
    assert example.execution.recovery_grace_s == 35.0
    assert example.public_dict()["execution"][
        "recovery_retry_interval_s"] == 10.0
    assert example.public_dict()["execution"]["recovery_grace_s"] == 35.0


def test_execution_recovery_policy_config_parsing_and_bounds(tmp_path):
    path = _write_config(tmp_path)
    path.write_text(path.read_text() + (
        "\n[execution]\n"
        "recovery_retry_interval_s = 12.5\n"
        "recovery_grace_s = 40.0\n"))
    config = load_controller_config(path)
    assert config.execution.recovery_retry_interval_s == 12.5
    assert config.execution.recovery_grace_s == 40.0
    for field, value in (("recovery_retry_interval_s", 0.5),
                         ("recovery_grace_s", -1.0)):
        bad_dir = tmp_path / field
        bad_dir.mkdir()
        bad = bad_dir / "bad.toml"
        bad.write_text(_write_config(bad_dir).read_text() + (
            "\n[execution]\n"
            f"{field} = {value}\n"))
        with pytest.raises(ControllerConfigError):
            load_controller_config(bad)


def test_config_rejects_non_fixed_profile_bad_targets_and_write_credentials(tmp_path):
    path = _write_config(tmp_path)
    assert load_controller_config(path).desired == FIXED_PASSIVE

    bad = tmp_path / "bad.toml"
    bad.write_text(path.read_text().replace("profile = \"fixed_passive\"",
                                            "profile = \"adaptive\""))
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)
    # Phase 11: reviewed Fixed Passive bounds are accepted in the config file;
    # out-of-bounds values, fixed-field changes and blo > bup remain rejected.
    accepted = tmp_path / "accepted-reviewed-bounds.toml"
    accepted.write_text(path.read_text().replace("blo_w = 100", "blo_w = 150"))
    assert load_controller_config(accepted).desired["blo_w"] == 150
    for old, new in (
            ("blo_w = 100", "blo_w = 999"),
            ("mode = 3", "mode = 2"),
            ("timeout_s = 0", "timeout_s = 5"),
            ("blo_w = 100", "blo_w = 401")):
        bad.write_text(path.read_text().replace(old, new))
        with pytest.raises(ControllerConfigError):
            load_controller_config(bad)
    bad.write_text(path.read_text().replace(
        "blo_w = 100", "blo_w = 400").replace(
        "bup_w = 400", "bup_w = 100"))
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)
    bad.write_text(path.read_text() + 'command_token_file = "/tmp/secret"\n')
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)
    bad.write_text(path.read_text().replace('device_id = "inverter_home"',
                                            'device_id = "inverter_unknown"'))
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)
    lab = tmp_path / "labor.toml"
    lab.write_text(path.read_text().replace(
        'device_id = "inverter_home"', 'device_id = "inverter_lab"') +
        '\n[execution]\nrestoration_write_reserve = 1\n')
    lab_config = load_controller_config(lab)
    assert lab_config.device_id == "inverter_lab"
    assert lab_config.execution.max_writes_per_boot == 8
    assert lab_config.execution.restoration_write_reserve == 1
    assert lab_config.public_dict()["execution"][
        "restoration_write_reserve"] == 1
    bad.write_text(path.read_text() +
                   "\n[execution]\nrestoration_write_reserve = 0\n")
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)
    bad.write_text(path.read_text().replace('bind_address = "127.0.0.1"',
                                            'bind_address = "0.0.0.0"'))
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)
    bad.write_text(path.read_text().replace('address = "127.0.0.1"',
                                            'address = "192.0.2.10"'))
    with pytest.raises(ControllerConfigError):
        load_controller_config(bad)


def test_snapshot_read_client_binds_expected_device_id(tmp_path):
    token = tmp_path / "snapshot.token"
    token.write_text("snapshot-token")
    token.chmod(0o600)
    source = SnapshotSourceConfig(
        address="127.0.0.1", port=18082, token_file=str(token),
        use_tls=False, network_timeout_s=0.5)

    class FakeSnapshotClient:
        expected_device_id = "inverter_home"

        def __init__(self, device_id):
            self.device_id = device_id

        def fetch_snapshot(self):
            return {
                "sequence": 1,
                "device_id": self.device_id,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "blocks": {},
            }

    adapter = SnapshotReadClient(
        source, client=FakeSnapshotClient("inverter_lab"),
        expected_device_id="inverter_lab")
    assert adapter._load()["device_id"] == "inverter_lab"

    mismatch = SnapshotReadClient(
        source, client=FakeSnapshotClient("inverter_home"),
        expected_device_id="inverter_lab")
    with pytest.raises(SnapshotClientError) as exc_info:
        mismatch._load()
    assert exc_info.value.category == "snapshot_identity_mismatch"


def test_fixed_passive_matches_continuous_compare_reads_required_evidence(tmp_path):
    transport = ReadOnlyFakeTransport()
    controller, _clock = _controller(tmp_path, transport)
    report = controller.run_cycle()
    assert report["shadow_only"] is True
    assert report["physical_write_capability"] is False
    assert report["command_credentials_configured"] is False
    assert report["overall_status"] == "matches"
    assert report["configuration"]["status"] == "matches"
    assert report["configuration"]["actual"] == {
        "mode": 3, "mode_label": "passive", "gdes_w": 0, "blo_w": 100,
        "bup_w": 400, "timeout_s": 0, "timeout_action": 0,
    }
    assert report["configuration"]["differences"] == []
    assert report["evidence"]["soc_pct"] == 70
    assert report["evidence"]["bms_soc_pct"] == 70
    assert report["evidence"]["operating_state"] == {"operating_state": 2}
    assert report["evidence"]["battery"]["power_w"] == 100
    assert report["evidence"]["faults"]["active_count"] == 0
    assert report["evidence"]["faults"]["unknown_active_count"] == 0
    assert report["evidence"]["protection"]["bms_protection_0_raw"] == 0
    assert report["evidence"]["protection"]["bms_alarms_raw"] == 0
    assert report["evidence"]["protection"]["battery_charge_current_limit_a"] == 2.66
    # All requests were exact read calls; no write method was available/called.
    assert transport.calls
    assert all(count > 0 for _, count in transport.calls)
    # A second cycle reuses fresh masks (no mask re-read inside mask_refresh).
    first_count = len(transport.calls)
    controller.run_cycle()
    assert len(transport.calls) > first_count
    assert (0x1180, 4) not in transport.calls[first_count:]
    controller.close()


def test_difference_and_missing_evidence_reporting_never_substitutes(tmp_path):
    clock = FakeClock()
    words = dict(DEFAULT_WORDS)
    words[0x1110] = 0  # Self-use differs from desired Passive
    transport = ReadOnlyFakeTransport(words)
    controller, _ = _controller(tmp_path, transport, clock)
    report = controller.run_cycle()
    assert report["configuration"]["status"] == "differs"
    assert report["overall_status"] == "differs"
    assert report["configuration"]["differences"] == [
        {"field": "mode", "desired": 3, "actual": 0}]
    controller.close()

    tmp2 = tmp_path / "missing"
    tmp2.mkdir()
    clock2 = FakeClock()
    failing = ReadOnlyFakeTransport(fail_addresses={0x1187})
    controller2, _ = _controller(tmp2, failing, clock2)
    report2 = controller2.run_cycle()
    assert report2["overall_status"] == "cannot_verify"
    assert report2["configuration"]["status"] == "cannot_verify"
    assert "passive_schedule_timeout" in report2["configuration"]["blockers"]
    assert report2["configuration"]["actual"]["gdes_w"] is None
    assert report2["configuration"]["actual"]["blo_w"] is None
    assert report2["evidence"]["blocks"]["passive_schedule"]["usable"] is False
    assert report2["evidence"]["blocks"]["passive_schedule"]["outcome"] == "timeout"
    assert report2["evidence"]["soc_pct"] == 70  # unaffected block remains explicit
    controller2.close()


def test_unsupported_by_mask_does_not_request_or_fabricate(tmp_path):
    clock = FakeClock()
    supported = {0x1180, 0x1181, 0x1182, 0x1183, 0x1184, 0x1185}
    words = dict(DEFAULT_WORDS)
    for index, word in enumerate(_mask_words(0x1180, supported)):
        words[0x1180 + index] = word
    transport = ReadOnlyFakeTransport(words)
    controller, _ = _controller(tmp_path, transport, clock)
    report = controller.run_cycle()
    assert report["configuration"]["status"] == "cannot_verify"
    assert report["overall_status"] == "cannot_verify"
    assert report["evidence"]["blocks"]["passive_schedule"]["outcome"] == "unsupported_by_mask"
    assert "passive_schedule_unsupported_by_mask" in report["limitations"]
    assert (0x1187, 6) not in transport.calls
    # timeout/action was supported and decoded, schedule was not fabricated
    assert report["configuration"]["actual"]["timeout_s"] == 0
    assert report["configuration"]["actual"]["bup_w"] is None
    controller.close()


def test_freshness_tracks_age_and_status_turns_cannot_verify(tmp_path):
    clock = FakeClock()
    transport = ReadOnlyFakeTransport()
    controller, _ = _controller(tmp_path, transport, clock)
    assert controller.run_cycle()["overall_status"] == "matches"
    calls_before = len(transport.calls)
    clock.advance(16.0)  # > freshness_max_age_s=15
    report = controller.status()
    assert len(transport.calls) == calls_before  # status read performs no I/O
    assert report["overall_status"] == "cannot_verify"
    assert report["configuration"]["status"] == "cannot_verify"
    assert report["evidence"]["blocks"]["passive_schedule"]["outcome"] == "stale"
    assert report["configuration"]["actual"]["mode"] is None
    assert "passive_schedule_stale" in report["blockers"]
    assert "passive_schedule" in report["freshness"]["stale_or_unusable_blocks"]
    # Publication age is explicit and does not pretend the cached evaluation
    # is still fresh after the configured freshness window.
    assert report["status_publication"]["fresh"] is False
    assert report["status_publication"]["stale"] is True
    assert report["status_publication"]["stale_reason"] == \
        "status_publication_age_exceeded"
    controller.close()


def test_communication_loss_backoff_recovery_and_no_write_retry(tmp_path):
    clock = FakeClock()
    transport = ReadOnlyFakeTransport()
    controller, _ = _controller(tmp_path, transport, clock)
    transport.fail_all = True
    report = controller.run_cycle()
    assert report["overall_status"] == "cannot_verify"
    assert report["communication"]["state"] == "lost"
    assert report["communication"]["consecutive_failures"] == 1
    assert controller.next_poll_interval() == 1.0
    clock.advance(1.0)
    report = controller.run_cycle()
    assert report["communication"]["consecutive_failures"] == 2
    assert controller.next_poll_interval() == 2.0
    transport.fail_all = False
    clock.advance(2.0)
    report = controller.run_cycle()
    assert report["overall_status"] == "matches"
    assert report["communication"]["state"] == "recovered"
    assert report["communication"]["consecutive_failures"] == 0
    assert controller.next_poll_interval() == 5.0
    assert report["status_publication"]["fresh"] is True
    assert report["status_publication"]["source"] == "background_cycle"
    assert report["status_publication"]["evaluated_at"]
    events = [row["event"] for row in controller.events(limit=100)["events"]]
    assert events.count("communication_lost") == 1
    assert events.count("communication_recovered") == 1
    controller.close()


def test_persistent_state_event_log_restart_and_bounded_rotation(tmp_path):
    clock = FakeClock()
    transport = ReadOnlyFakeTransport()
    controller, _ = _controller(tmp_path, transport, clock)
    controller.run_cycle()
    controller.close()
    state_path = tmp_path / "state/state.json"
    assert state_path.is_file()
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    state = json.loads(state_path.read_text())
    assert state["schema"] == "ari_sofar_ems_controller_state_v1"
    assert state["restart_count"] == 1
    assert state["poll_count"] == 1
    assert state["last_overall_status"] == "matches"
    assert state["shadow_only"] is True

    restarted, _ = _controller(tmp_path, ReadOnlyFakeTransport(), clock)
    assert restarted.restart_count == 2
    assert restarted.restart_recovered is True
    before = restarted.status()
    assert before["overall_status"] == "cannot_verify"  # no stale evidence reused
    assert before["controller"]["poll_count"] == 1
    assert restarted.previous_persisted_report["overall_status"] == "matches"
    restarted.run_cycle()
    restarted.close()
    rows = json.loads(state_path.read_text())
    assert rows["restart_count"] == 2
    assert rows["poll_count"] == 2
    events = EventLog(tmp_path / "state/events", fsync=False).read(limit=100)
    assert any(row["event"] == "controller_started" and
               row["details"]["restart_recovered"] is True for row in events)

    # Bounded rotation and hash-chain integrity.
    log = EventLog(tmp_path / "bounded", max_bytes=1024, max_files=3, fsync=False)
    for index in range(60):
        log.append("test_event", details={"index": index, "pad": "x" * 40})
    files = list((tmp_path / "bounded").glob("events-*.jsonl"))
    assert len(files) <= 3
    assert log.storage_bytes() <= 1024 * 3
    kept = log.read(limit=5)
    assert len(kept) == 5
    assert [row["sequence"] for row in kept] == sorted(
        row["sequence"] for row in kept)
    for row in kept:
        payload = {key: value for key, value in row.items() if key != "hash"}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True)
        assert hashlib.sha256(canonical.encode()).hexdigest() == row["hash"]


def test_loopback_authenticated_status_api_read_only(tmp_path):
    clock = FakeClock()
    controller, _ = _controller(tmp_path, ReadOnlyFakeTransport(), clock)
    controller.run_cycle()
    token_file = tmp_path / "api.token"
    token_file.write_text("viewer-status-token")
    token_file.chmod(0o600)
    api_config = ApiConfig(enabled=True, bind_address="127.0.0.1", port=0,
                           token_file=str(token_file))
    api = StatusApi(api_config, controller).start()
    base = f"http://127.0.0.1:{api.port}"

    def request(path, *, method="GET", token=None):
        req = urllib.request.Request(base + path, method=method)
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        status, _ = request("/v1/status")
        assert status == 401
        status, _ = request("/v1/status", token="wrong")
        assert status == 401
        status, payload = request("/v1/status", token="viewer-status-token")
        assert status == 200
        assert payload["overall_status"] == "matches"
        assert payload["shadow_only"] is True
        assert payload["physical_write_capability"] is False
        status, payload = request("/v1/events?limit=5",
                                  token="viewer-status-token")
        assert status == 200
        assert payload["count"] >= 1
        status, payload = request("/v1/status", method="POST",
                                  token="viewer-status-token")
        assert status == 405
        assert payload["error"] == "shadow_read_only_api"
        status, _ = request("/v1/command/write", token="viewer-status-token")
        assert status == 404
    finally:
        api.stop()
        controller.close()
    with pytest.raises(ControllerConfigError):
        load_controller_config(tmp_path / "missing.toml")


def test_publication_max_age_never_exceeds_freshness_window(tmp_path):
    clock = FakeClock()
    path = _write_config(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace(
        "poll_interval_s = 5.0", "poll_interval_s = 10.0"),
        encoding="utf-8")
    config = load_controller_config(path)
    controller = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        report = controller.run_cycle()
        publication = report["status_publication"]
        assert publication["max_age_s"] == 15.0
        assert publication["fresh"] is True
        clock.advance(15.1)
        stale = controller.status()
        assert stale["status_publication"]["fresh"] is False
    finally:
        controller.close()


def test_published_status_is_decoupled_from_lock_io_and_exposes_freshness(
        tmp_path):
    class BlockingTransport(ReadOnlyFakeTransport):
        def __init__(self):
            super().__init__()
            self.block = threading.Event()
            self.release = threading.Event()
            self.entered = threading.Event()

        def read_holding_registers(self, address, count):
            if self.block.is_set():
                self.entered.set()
                assert self.release.wait(3.0)
            return super().read_holding_registers(address, count)

    clock = FakeClock()
    transport = BlockingTransport()
    controller, _ = _controller(tmp_path, transport, clock)
    initial = controller.run_cycle()
    publication = initial["status_publication"]
    assert publication["contract"] == "ems_controller_status_publication_v1"
    assert publication["authoritative"] is True
    assert publication["source"] == "background_cycle"
    assert publication["evaluated_at"] and publication["published_at"]
    assert publication["age_s"] == 0.0
    assert publication["fresh"] is True
    assert publication["stale"] is False

    token_file = tmp_path / "api.token"
    token_file.write_text("viewer-status-token")
    token_file.chmod(0o600)
    api_config = ApiConfig(enabled=True, bind_address="127.0.0.1", port=0,
                           token_file=str(token_file))
    api = StatusApi(api_config, controller).start()
    base = f"http://127.0.0.1:{api.port}"
    calls_before = len(transport.calls)

    def fetch(path):
        request = urllib.request.Request(base + path)
        request.add_header("Authorization", "Bearer viewer-status-token")
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=2) as response:
            payload = json.loads(response.read())
        return response.status, payload, time.monotonic() - started

    cycle_result = {}
    cycle_thread = threading.Thread(
        target=lambda: cycle_result.setdefault("report", controller.run_cycle()),
        daemon=True)
    try:
        transport.block.set()
        cycle_thread.start()
        assert transport.entered.wait(2.0)
        # A configuration request legitimately waits on controller._lock while
        # a read cycle is blocked.  Threaded status serving must still answer
        # concurrent /v1/status and /v1/execution immediately from publication.
        config_result = {}
        config_thread = threading.Thread(
            target=lambda: config_result.setdefault(
                "response", fetch("/v1/configuration")),
            daemon=True)
        config_thread.start()
        time.sleep(0.1)
        assert config_thread.is_alive()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(fetch, "/v1/status"),
                       pool.submit(fetch, "/v1/execution")]
            responses = [future.result(timeout=3.0) for future in futures]
        status_code, status_payload, status_elapsed = responses[0]
        exec_code, execution_payload, exec_elapsed = responses[1]
        assert status_code == 200 and exec_code == 200
        assert status_elapsed < 1.0 and exec_elapsed < 1.0
        assert status_payload["overall_status"] == "matches"
        assert status_payload["status_publication"]["fresh"] is True
        assert status_payload["status_publication"]["source"] == \
            "background_cycle"
        assert execution_payload["status_publication"]["fresh"] is True
        assert execution_payload["status_publication"]["evaluated_at"]
        assert len(transport.calls) == calls_before
        assert config_thread.is_alive()
        transport.release.set()
        cycle_thread.join(3.0)
        config_thread.join(3.0)
        assert not cycle_thread.is_alive() and not config_thread.is_alive()
        assert config_result["response"][0] == 200
        assert cycle_result["report"]["status_publication"]["fresh"] is True
        # Advancing past the publication max age (2 * poll_interval, min 5 s)
        # marks the cached evaluation stale while status still performs no I/O.
        clock.advance(11.0)
        calls_after_cycle = len(transport.calls)
        stale = controller.status()
        published_exec = controller.published_execution_status()
        assert len(transport.calls) == calls_after_cycle
        assert stale["overall_status"] == "matches"  # blocks still <15 s old
        assert stale["status_publication"]["fresh"] is False
        assert stale["status_publication"]["stale"] is True
        assert stale["status_publication"]["age_s"] == 11.0
        assert stale["status_publication"]["max_age_s"] == 10.0
        assert published_exec["status_publication"]["fresh"] is False
    finally:
        transport.release.set()
        cycle_thread.join(3.0)
        api.stop()
        controller.close()


def test_cli_check_validates_credentials_without_creating_state(tmp_path, capsys):
    from ari_sofar.ems_controller.cli import main
    _write_config(tmp_path)
    state_dir = tmp_path / "state"
    assert not state_dir.exists()
    assert main(["--config", str(tmp_path / "controller.toml"), "--check"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["configuration"] == "valid"
    assert payload["shadow_only"] is True
    assert payload["command_credentials_configured"] is False
    assert not state_dir.exists()
    (tmp_path / "gateway.token").chmod(0o644)
    assert main(["--config", str(tmp_path / "controller.toml"), "--check"]) == 2
    assert "permissions are too open" in capsys.readouterr().err


def test_static_zero_write_guarantee_and_independent_imports():
    forbidden_calls = {
        "write_holding_register", "write_multiple_registers", "write_registers",
        "CommandGatewayClient", "PhysicalCommandClient",
    }
    forbidden_text = ("command_token", "/v1/command/write", "write_holding_registers",
                      "write_multiple_registers")
    for path in PACKAGE.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id not in forbidden_calls, (path, node.id)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = ([alias.name for alias in node.names]
                         if isinstance(node, ast.Import) else [node.module or ""])
                joined = " ".join(names)
                assert "ari_sofar.web" not in joined
                assert "ari_sofar.storage" not in joined
                assert "ari_sofar.ems." not in joined
                assert "ari_sofar.acquisition" not in joined
                assert "command" not in joined
        # api.py uses HTTPResponse.write for socket output only; the transport
        # read call is the only Modbus interaction in client.py.
        if path.name == "client.py":
            tree = ast.parse(source)
            called = [node.func.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Call) and
                      isinstance(node.func, ast.Attribute)]
            assert "read_holding_registers" in called
            assert "write_holding_registers" not in called
        if path.name in ("config.py", "controller.py", "client.py", "plan.py"):
            for text in forbidden_text:
                assert text not in source, (path, text)


def test_loopback_gateway_authenticated_fc03_e2e_zero_writes(tmp_path):
    from test_modbus_rtu import frame
    from test_remote_rtu import (GatewayAllowInterval, GatewaySerial,
                                 SerialFactory, _channel, running_gateway)

    class RecordingSerial(GatewaySerial):
        pass

    serial = RecordingSerial(dict(DEFAULT_WORDS))
    factory = SerialFactory(serial)
    allowlist = tuple(GatewayAllowInterval(1, address, count) for address, count in (
        (0x0400, 4), (0x0404, 1), (0x0405, 18), (0x0432, 12),
        (0x0604, 6), (0x0640, 4), (0x0644, 2), (0x1100, 4),
        (0x1110, 1), (0x1180, 4), (0x1184, 2), (0x1187, 6),
        (0x9000, 4), (0x900E, 8), (0x9016, 2), (0x900B, 1),
    ))
    _write_config(tmp_path)  # creates the owner-only gateway read token file
    channel = _channel(path=f"/dev/fake-controller-{os.getpid()}",
                       allowlist=allowlist, serial_timeout_s=0.2)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         serial_factories={"inverter_1": factory},
                         token="read-only-token",
                         token_path=tmp_path / "gateway.token") as gateway:
        config = load_controller_config(_write_config(tmp_path, port=gateway["port"]))
        controller = ShadowController(config)
        try:
            report = controller.run_cycle()
            assert report["overall_status"] == "matches"
            assert serial.writes
            for request in serial.writes:
                assert len(request) >= 8
                assert request[1] == 0x03  # FC03 only, never FC16/FC06
            assert not any(request[1] in (0x06, 0x10) for request in serial.writes)
        finally:
            controller.close()


class FakeSnapshotEvidenceClient:
    """Synthetic snapshot-source client with configurable local block age."""

    def __init__(self, clock, *, age_s=6.0):
        self.clock = clock
        self.age_s = age_s
        self.fail = False
        self.calls = []

    def read(self, address, count):
        from ari_sofar.ems_controller.client import ReadOutcome
        self.calls.append((address, count))
        if self.fail:
            return ReadOutcome(
                False, None, "snapshot_unavailable",
                "synthetic local snapshot unavailable",
                retryable_communication_error=True,
                source="local_acquisition_snapshot",
                snapshot_generation=1)
        response_at = (self.clock.wall() - timedelta(seconds=self.age_s)).isoformat()
        return ReadOutcome(
            True, [DEFAULT_WORDS.get(address + offset, 0)
                   for offset in range(count)],
            source="local_acquisition_snapshot",
            request_started_at=response_at,
            response_received_at=response_at,
            latency_ms=40.0, snapshot_sequence=1, age_s=self.age_s,
            snapshot_generation=1,
            provenance={"source": "local_acquisition",
                        "device_id": "inverter_home"})

    def close(self):
        pass


def _snapshot_controller(tmp_path, *, poll_interval_s=10.0,
                         freshness_max_age_s=15.0, age_s=6.0):
    token = tmp_path / "snapshot.token"
    token.write_text("snapshot-token")
    token.chmod(0o600)
    state = tmp_path / "state"
    path = tmp_path / "snapshot-controller.toml"
    path.write_text(f'''enabled = true
device_id = "inverter_home"
profile = "fixed_passive"
source = "snapshot"
poll_interval_s = {poll_interval_s}
freshness_max_age_s = {freshness_max_age_s}
mask_refresh_s = 300.0
mask_max_age_s = 360.0
comm_backoff_s = [1.0, 2.0, 5.0, 10.0, 30.0]
state_persist_interval_s = 60.0
state_dir = "{state}"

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
port = 18082
token_file = "{token}"
use_tls = false
network_timeout_s = 4.0

[api]
enabled = false
bind_address = "127.0.0.1"
port = 18090
token_file = "{tmp_path / 'api.token'}"

[event_log]
max_bytes = 1048576
max_files = 4
fsync = false
''', encoding="utf-8")
    clock = FakeClock()
    client = FakeSnapshotEvidenceClient(clock, age_s=age_s)
    controller = ShadowController(
        load_controller_config(path), client=client, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, client, clock


def test_snapshot_publication_refresh_prevents_cached_age_transient(tmp_path):
    controller, client, clock = _snapshot_controller(
        tmp_path, poll_interval_s=10.0, freshness_max_age_s=15.0, age_s=6.0)
    try:
        report = controller.run_cycle()
        assert report["overall_status"] == "matches"
        assert report["status_publication"]["source"] == "background_cycle"
        assert controller.snapshot_publication_refresh_interval_s() == \
            pytest.approx(1.875)
        # Across more than a full 10 s poll interval, lightweight snapshot
        # refreshes keep evidence age well below the unchanged 15 s threshold.
        sequences = {report["status_publication"]["sequence"]}
        for _ in range(12):
            clock.advance(1.0)
            refreshed = controller.refresh_snapshot_publication()
            assert refreshed["overall_status"] == "matches"
            assert refreshed["blockers"] == []
            assert refreshed["freshness"]["stale_or_unusable_blocks"] == []
            assert refreshed["status_publication"]["fresh"] is True
            assert refreshed["status_publication"]["source"] == "snapshot_refresh"
            sequences.add(refreshed["status_publication"]["sequence"])
            assert controller.status()["overall_status"] == "matches"
        assert len(sequences) == 13
        # Genuine old/failed snapshot evidence is still reported, never hidden.
        client.age_s = 16.0
        clock.advance(1.0)
        stale = controller.refresh_snapshot_publication()
        assert stale["overall_status"] == "cannot_verify"
        assert "energy_storage_mode_stale" in stale["blockers"]
        assert "energy_storage_mode" in \
            stale["freshness"]["stale_or_unusable_blocks"]
        assert stale["status_publication"]["fresh"] is True
        client.fail = True
        clock.advance(1.0)
        unavailable = controller.refresh_snapshot_publication()
        assert unavailable["overall_status"] == "cannot_verify"
        assert any("snapshot_unavailable" in blocker
                   for blocker in unavailable["blockers"])
        client.fail = False
        client.age_s = 6.0
        clock.advance(1.0)
        recovered = controller.refresh_snapshot_publication()
        assert recovered["overall_status"] == "matches"
        assert recovered["blockers"] == []
    finally:
        controller.close()


def test_run_forever_refreshes_snapshot_publication_between_cycles(tmp_path):
    controller, client, clock = _snapshot_controller(
        tmp_path, poll_interval_s=10.0, freshness_max_age_s=15.0, age_s=6.0)
    calls = []

    class AdvancingStopEvent:
        def __init__(self, stop_at):
            self.stop_at = stop_at

        def is_set(self):
            return clock.monotonic() >= self.stop_at

        def wait(self, timeout):
            remaining = max(0.0, self.stop_at - clock.monotonic())
            clock.advance(min(timeout, remaining))
            return self.is_set()

    original_refresh = controller.refresh_snapshot_publication

    def counted_refresh():
        calls.append(clock.monotonic())
        return original_refresh()

    controller.refresh_snapshot_publication = counted_refresh
    try:
        controller.run_forever(stop_event=AdvancingStopEvent(12.0))
        assert len(calls) >= 5
        status = controller.status()
        assert status["overall_status"] == "matches"
        assert status["freshness"]["stale_or_unusable_blocks"] == []
        assert status["status_publication"]["fresh"] is True
        # Full background cycles and lightweight publication refreshes both
        # advanced the publication sequence.
        assert status["status_publication"]["sequence"] >= 7
        assert status["status_publication"]["source"] == "snapshot_refresh"
    finally:
        controller.close()
