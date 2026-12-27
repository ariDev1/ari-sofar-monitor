"""Phase 8.5C lightweight owner-snapshot acceptance harness tests.

Synthetic loopback owner APIs, temporary state directories and a synthetic
lightweight Viewer only. No production config/database/service, serial port,
gateway, inverter, physical command, deployment or /mnt access is used.
"""
from __future__ import annotations

import copy
from dataclasses import replace as dc_replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from ari_sofar import __version__
from ari_sofar import acceptance as acceptance_module
from ari_sofar.acceptance import (
    ARCHITECTURE_OWNER_SNAPSHOTS, LOCAL_OWNER_SNAPSHOT_CONTRACT,
    AcceptanceError, ObservationOptions, OwnerObservationTarget,
    evaluate_run, load_owner_config, load_thresholds,
    main as acceptance_main, run_observation, validate_recovery_state,
)
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner

from test_shared_acquisition import (
    FakeReadTransport, _owner, _seed_known_pcu_identities,
)
from test_pcu_selected_identity import _PcuIdentityTransport, _labor_owner


class ArchitectureClock:
    """Shared deterministic wall/monotonic clock for observer and owners."""

    def __init__(self, start_epoch: float):
        self.now = float(start_epoch)
        self.on_sleep = None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))
        if self.on_sleep is not None:
            self.on_sleep(self.now)

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> datetime:
        return datetime.fromtimestamp(self.now, timezone.utc)

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)




def _refresh_block_timestamps(snapshot: dict, stamp: str) -> None:
    blocks = snapshot.get("blocks")
    if not isinstance(blocks, dict):
        return
    for block in blocks.values():
        if not isinstance(block, dict):
            continue
        if block.get("outcome") in ("not_acquired", "mask_not_acquired",
                                    "not_attempted"):
            continue
        if block.get("request_started_at") is not None:
            block["request_started_at"] = stamp
        if block.get("response_received_at") is not None:
            block["response_received_at"] = stamp


def _thresholds(**overrides):
    base = {
        "interval_s": 1.0,
        "http_timeout_s": 2.0,
        "max_api_p95_ms": 2000.0,
        "max_api_max_ms": 5000.0,
        "max_collector_gap_s": 5.0,
        "max_cycle_gap_s": 2.0,
        "max_unexplained_gaps": 0,
        "max_provenance_violations": 0,
        "max_missing_timestamps": 0,
        "max_decode_errors": 0,
        "max_storage_errors": 0,
        "max_measurement_db_errors": 0,
        "max_overruns": 0,
        "rss_warmup_s": 0.0,
        "max_rss_growth_ratio": 1.0,
        "max_thread_growth": 20,
        "max_fd_growth": 20,
        "min_free_bytes": 1024,
        "min_free_fraction": 0.0,
        "max_wal_bytes": 64 * 1024 * 1024,
        "max_database_growth_fraction": 1.0,
        "max_database_growth_bytes": 10 * 1024 * 1024,
        "require_managed_revision": True,
        "require_version_consistency": True,
        "require_read_only_get_only": True,
        "require_process_metrics": True,
        "require_recovery_validation": True,
        "require_measurement_database": True,
        "require_enabled_device": True,
        "require_device_latest": True,
        "require_target_pid": True,
        "require_backup_manifest_for_7d": False,
    }
    base.update(overrides)
    return load_thresholds(overrides=base)


def _ari_owner_config(tmp_path: Path, clock: ArchitectureClock):
    directory = tmp_path / "ari"
    directory.mkdir(parents=True, exist_ok=True)
    overrides = dict(
        device_id="inverter_home",
        owner_id="omarchy-local-acquisition",
        state_dir=str(directory / "state"),
    )
    first, _ = _owner(
        directory, FakeReadTransport(), clock, **overrides)
    _seed_known_pcu_identities(first)
    first.run_cycle()
    first.close()
    config = first.config
    restarted = LocalAcquisitionOwner(
        config, transport=FakeReadTransport(), clock=clock.monotonic,
        wall_clock=clock.wall)
    _seed_known_pcu_identities(restarted)
    return directory, config, restarted


def _labor_owner_config(tmp_path: Path, clock: ArchitectureClock):
    directory = tmp_path / "labor"
    directory.mkdir(parents=True, exist_ok=True)
    overrides = dict(
        state_dir=str(directory / "state"),
        owner_id="toshi-local-acquisition",
    )
    first, _ = _labor_owner(
        directory, _PcuIdentityTransport(), clock, **overrides)
    first.run_cycle()
    first.close()
    config = first.config
    restarted = LocalAcquisitionOwner(
        config, transport=_PcuIdentityTransport(), clock=clock.monotonic,
        wall_clock=clock.wall)
    return directory, config, restarted


def _owner_target(owner, api, *, host_label: str,
                  pid: int | None = None) -> OwnerObservationTarget:
    state_dir = Path(owner.config.state_dir)
    return OwnerObservationTarget(
        device_id=owner.config.device_id,
        base_url=f"http://127.0.0.1:{api.port}",
        token_file=owner.config.api.token_file,
        host_label=host_label,
        pid=os.getpid() if pid is None else pid,
        databases=(state_dir / "summaries.sqlite3",),
        watch_paths=(state_dir,),
        checkpoint_path=state_dir / "energy_state.json",
    )


class ToggleViewer:
    """Minimal lightweight shared-snapshot Viewer probe fixture."""

    def __init__(self, version: str = __version__):
        self.version = version
        self.port: int | None = None
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.requests: list[str] = []

    def start(self) -> None:
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):  # noqa: N802
                fixture.requests.append(self.path)
                if self.path == "/api/v1/version":
                    body = json.dumps({
                        "version": fixture.version, "api": "v1",
                    }).encode("utf-8")
                    status = 200
                else:
                    body = json.dumps({"error": "not_found"}).encode("utf-8")
                    status = 404
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        server = Server(("127.0.0.1", self.port or 0), Handler)
        self.port = int(server.server_address[1])
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        self.server = server
        self.thread = thread

    def stop(self) -> None:
        server, thread = self.server, self.thread
        self.server = None
        self.thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5.0)

    @property
    def url(self) -> str:
        if self.port is None:
            raise AssertionError("viewer fixture not started")
        return f"http://127.0.0.1:{self.port}"


def _start_owner_api(owner) -> LocalAcquisitionApi:
    return LocalAcquisitionApi(
        dc_replace(owner.config.api, port=0), owner).start()


def test_owner_snapshot_harness_covers_ari_labor_with_viewer_shutdown_restart(
        tmp_path):
    start = time.time()
    clock = ArchitectureClock(start)
    _ari_dir, aria_config, aria = _ari_owner_config(tmp_path, clock)
    _labor_dir, labor_config, labor = _labor_owner_config(tmp_path, clock)
    aria.run_cycle()
    labor.run_cycle()
    aria_api = _start_owner_api(aria)
    labor_api = _start_owner_api(labor)
    viewer = ToggleViewer()
    viewer.start()
    targets = (
        _owner_target(aria, aria_api, host_label="ARI Omarchy"),
        _owner_target(labor, labor_api, host_label="Labor Toshi"),
    )
    viewer_state = {"down": False}

    def on_sleep(epoch: float) -> None:
        aria.run_cycle()
        labor.run_cycle()
        elapsed = epoch - start
        if elapsed >= 2.0 and not viewer_state["down"]:
            viewer.stop()
            viewer_state["down"] = True
        elif elapsed >= 4.0 and viewer_state["down"]:
            viewer.start()
            viewer_state["down"] = False

    clock.now = time.time()
    start = clock.now
    clock.on_sleep = on_sleep
    thresholds = _thresholds(
        interval_s=1.0, max_collector_gap_s=5.0, max_cycle_gap_s=2.0,
        require_recovery_validation=True, require_target_pid=True)
    try:
        summary = run_observation(
            ObservationOptions(
                base_url="",
                run_dir=tmp_path / "run-both",
                duration_seconds=5.0,
                interval_seconds=1.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=targets,
                viewer_url=viewer.url,
                thresholds=thresholds,
                validate_recovery=True,
            ),
            clock=clock, sleep=clock.sleep)
    finally:
        viewer.stop()
        aria_api.stop()
        labor_api.stop()
        aria.close()
        labor.close()

    assert summary["ok"] is True, summary["failures"]
    assert summary["architecture"] == ARCHITECTURE_OWNER_SNAPSHOTS
    assert summary["measurement"]["owner_snapshots"] is True
    assert summary["measurement"]["new_cycles"] > 0
    assert summary["measurement"]["violations"]["pcu_attribution"] == 0
    assert summary["measurement"]["violations"]["energy_continuity"] == 0
    assert summary["measurement"]["unexplained_gap_count"] == 0
    assert summary["measurement"]["gaps"] == []
    owners = summary["owners"]
    assert set(owners) == {"inverter_home", "inverter_lab"}
    for device_id, expected_serial in (
            ("inverter_home", "ARI-PCU-0001"),
            ("inverter_lab", "SQ200402K5C233091358")):
        owner = owners[device_id]
        assert owner["snapshot_samples"] == 6
        assert owner["status_samples"] == 6
        assert owner["health_samples"] == 6
        assert owner["new_cycles"] >= 5
        assert owner["new_measurements"] > 0
        assert all(value == 0 for value in owner["violations"].values())
        assert owner["pcu"]["verified_blocks"] > 0
        assert owner["pcu"]["selected_modules"] == [1]
        assert owner["pcu"]["identity_serials"]["1"] == [expected_serial]
        assert owner["energy"]["decreases"] == []
        assert owner["energy"]["counters"]
        assert owner["gaps"] == []
        resource = summary["resources"]["owners"][device_id]
        assert resource["process_samples"] == 6
        assert resource["process"]["max_rss_bytes"] > 0
        assert resource["databases"]
        assert all(
            item["required_reserve_bytes"] >= 1024
            for item in resource["filesystems"].values())
    assert summary["recovery"]["start"]["ok"] is True
    assert summary["recovery"]["end"]["ok"] is True
    assert all(
        item["ok"] for item in summary["recovery"]["start"]["checkpoints"])
    assert all(
        item["ok"] for item in summary["recovery"]["end"]["checkpoints"])
    assert summary["viewer"]["configured"] is True
    assert summary["viewer"]["required"] is False
    assert summary["viewer"]["unavailable_samples"] >= 1
    assert summary["viewer"]["outages"]
    assert summary["viewer"]["recovered_after_outage"] is True
    assert summary["read_only_boundary"]["get_only"] is True
    assert summary["read_only_boundary"]["write_requests"] == 0
    # Owner summary SQLite stores, not Viewer continuous measurement SQLite.
    assert all(
        Path(path).name == "summaries.sqlite3"
        for path in summary["resources"]["owners"]["inverter_home"][
            "databases"])
    assert not any(
        "measurements.sqlite3" in path
        for path in summary["recovery"]["owner_databases"]["inverter_home"])
    # Viewer requests occurred before shutdown and after restart, yet no
    # Viewer availability gate is included in failures.
    assert len(viewer.requests) >= 2


@pytest.mark.parametrize("profile", ["72h", "7d"])
def test_owner_snapshot_harness_accelerated_72h_and_7d_profiles(
        tmp_path, profile):
    start = time.time()
    clock = ArchitectureClock(start)
    _ari_dir, _aria_config, aria = _ari_owner_config(tmp_path, clock)
    _labor_dir, _labor_config, labor = _labor_owner_config(tmp_path, clock)
    aria.run_cycle()
    labor.run_cycle()
    aria_api = _start_owner_api(aria)
    labor_api = _start_owner_api(labor)
    targets = (
        _owner_target(aria, aria_api, host_label="ARI Omarchy"),
        _owner_target(labor, labor_api, host_label="Labor Toshi"),
    )
    clock.now = time.time()
    clock.on_sleep = lambda _epoch: (aria.run_cycle(), labor.run_cycle())
    duration = 72 * 3600.0 if profile == "72h" else 7 * 24 * 3600.0
    interval = 7200.0
    thresholds = _thresholds(
        interval_s=interval,
        max_collector_gap_s=interval * 2.0,
        max_cycle_gap_s=interval * 2.0,
        max_rss_growth_ratio=5.0,
        max_thread_growth=50,
        max_fd_growth=50,
        max_database_growth_fraction=10.0,
        max_database_growth_bytes=50 * 1024 * 1024,
        require_recovery_validation=True,
        require_target_pid=True,
    )
    try:
        summary = run_observation(
            ObservationOptions(
                base_url="",
                run_dir=tmp_path / f"run-{profile}",
                duration_seconds=duration,
                interval_seconds=interval,
                profile=profile,
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=targets,
                thresholds=thresholds,
                validate_recovery=True,
            ),
            clock=clock, sleep=clock.sleep)
    finally:
        aria_api.stop()
        labor_api.stop()
        aria.close()
        labor.close()

    assert summary["ok"] is True, (profile, summary["failures"])
    assert summary["acceptance_eligible"] is True
    expected_samples = int(duration // interval) + 1
    assert summary["observation"]["samples"] == expected_samples
    assert summary["observation"]["observed_seconds"] == duration
    assert summary["viewer"] == {"configured": False}
    for device_id in ("inverter_home", "inverter_lab"):
        owner = summary["owners"][device_id]
        assert owner["snapshot_samples"] == expected_samples
        assert owner["status_samples"] == expected_samples
        assert owner["new_cycles"] == expected_samples - 1
        assert owner["new_measurements"] > 0
        assert owner["unexplained_gap_count"] == 0
    assert summary["recovery"]["end"]["ok"] is True


class _FakeOwnerService:
    """Loopback owner API serving controlled snapshot/status/health payloads."""

    def __init__(self, health: dict, snapshot: dict, status: dict):
        self.health = copy.deepcopy(health)
        self.snapshot = copy.deepcopy(snapshot)
        self.status = copy.deepcopy(status)
        self.events: list[dict] = []
        self.requests: list[str] = []
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port: int | None = None

    def start(self) -> None:
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _send(self, code: int, payload: dict):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                fixture.requests.append(self.path)
                if self.path == "/v1/health":
                    self._send(200, fixture.health)
                elif self.path == "/v1/snapshot":
                    self._send(200, fixture.snapshot)
                elif self.path == "/v1/status":
                    self._send(200, fixture.status)
                elif self.path.startswith("/v1/events"):
                    from urllib.parse import parse_qs, urlparse
                    query = parse_qs(urlparse(self.path).query)
                    after = int(query.get("after_sequence", ["0"])[0])
                    limit = int(query.get("limit", ["1000"])[0])
                    rows = [item for item in fixture.events
                            if int(item.get("sequence", 0)) > after][:limit]
                    self._send(200, {
                        "contract": "ari_sofar_local_acquisition_snapshot_v1",
                        "read_only": True,
                        "count": len(rows),
                        "events": rows,
                        "storage_bytes": 0,
                        "retained_cursor": {
                            "after_sequence": after,
                            "before_sequence": None,
                            "newest_first": False,
                            "bounded_limit": min(max(1, limit), 1000),
                        },
                    })
                else:
                    self._send(404, {"error": "not_found"})

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        server = Server(("127.0.0.1", 0), Handler)
        self.port = int(server.server_address[1])
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        self.server = server
        self.thread = thread

    def stop(self) -> None:
        server, thread = self.server, self.thread
        self.server = None
        self.thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5.0)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def _captured_payloads(tmp_path: Path, *, device_id: str,
                       clock: ArchitectureClock) -> tuple[dict, dict, dict]:
    directory = tmp_path / f"capture-{device_id}"
    directory.mkdir(parents=True, exist_ok=True)
    if device_id == "inverter_lab":
        owner, _ = _labor_owner(
            directory, _PcuIdentityTransport(), clock,
            state_dir=str(directory / "state"),
            owner_id="toshi-local-acquisition")
    else:
        owner, _ = _owner(
            directory, FakeReadTransport(), clock,
            device_id=device_id, owner_id="omarchy-local-acquisition",
            state_dir=str(directory / "state"))
        _seed_known_pcu_identities(owner)
    try:
        snapshot = copy.deepcopy(owner.run_cycle())
        status = copy.deepcopy(owner.status())
    finally:
        owner.close()
    health = {
        "contract": LOCAL_OWNER_SNAPSHOT_CONTRACT,
        "service": "ari-sofar-local-acquisition",
        "service_version": __version__,
        "status": "ok",
        "read_only": True,
        "physical_write_capability": False,
    }
    return health, snapshot, status


def test_owner_harness_fails_closed_on_pcu_attribution_and_measurement_integrity(
        tmp_path):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    # PCU attribution violation: fresh selected value with inconsistent bracket.
    bad_pcu = copy.deepcopy(snapshot)
    check = bad_pcu["blocks"]["pcu_electrical"]["selector_check"]
    check["consistent"] = False
    bad_pcu["blocks"]["pcu_electrical"]["selector_check"] = check
    for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
        bad_pcu["blocks"][name]["selector_check"] = check
    service = _FakeOwnerService(health, bad_pcu, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        thresholds = _thresholds(
            interval_s=10.0, require_recovery_validation=False,
            require_target_pid=False, require_process_metrics=False,
            require_measurement_database=False)
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-pcu",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("pcu_attribution_violations")
                   for item in summary["failures"])
        assert summary["measurement"]["violations"]["pcu_attribution"] >= 1
    finally:
        service.stop()
    # Measurement integrity cases: missing raw, bad provenance, bad timestamp.
    for name, mutate, expected in (
        ("raw", lambda snap: snap["blocks"]["battery"].update(
            {"raw_words": None}),
         "measurement_raw_decode_integrity_violations"),
        ("provenance", lambda snap: snap["blocks"]["battery"][
            "provenance"].update({"device_id": "other-device"}),
         "measurement_provenance_violations"),
        ("timestamp", lambda snap: snap["blocks"]["battery"].update(
            {"response_received_at": "not-a-timestamp"}),
         "measurement_missing_timestamps"),
    ):
        bad = copy.deepcopy(snapshot)
        mutate(bad)
        service = _FakeOwnerService(health, bad, status)
        service.start()
        try:
            target = OwnerObservationTarget(
                device_id="inverter_home", base_url=service.url,
                pid=os.getpid(), watch_paths=(tmp_path,))
            summary = run_observation(
                ObservationOptions(
                    base_url="", run_dir=tmp_path / f"run-{name}",
                    duration_seconds=0.01, interval_seconds=10.0,
                    profile="custom",
                    architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                    owners=(target,), thresholds=_thresholds(
                        interval_s=10.0,
                        require_recovery_validation=False,
                        require_target_pid=False,
                        require_process_metrics=False,
                        require_measurement_database=False),
                    validate_recovery=False),
                clock=clock, sleep=clock.sleep)
            assert summary["ok"] is False, name
            assert expected in summary["failures"], (name, summary["failures"])
        finally:
            service.stop()


def test_owner_harness_energy_continuity_and_gap_classification(tmp_path):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    # Decreasing energy counter fails closed.
    service = _FakeOwnerService(health, snapshot, status)
    service.status["recording"]["energy"]["counters"][
        "integrated_battery_charge_wh"]["value_wh"] = 5.0
    service.start()
    clock.on_sleep = lambda _epoch: service.status["recording"]["energy"][
        "counters"]["integrated_battery_charge_wh"].update({"value_wh": 2.0})
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-energy",
                duration_seconds=1.0, interval_seconds=1.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=1.0,
                    require_recovery_validation=False,
                    require_target_pid=False,
                    require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("energy_continuity_violations")
                   for item in summary["failures"])
        assert summary["owners"]["inverter_home"]["energy"]["decreases"]
    finally:
        service.stop()

    # Unexplained acquisition gap vs recorded communication-failure gap.
    for recorded in (False, True):
        start = time.time()
        clock = ArchitectureClock(start)
        health, snapshot, status = _captured_payloads(
            tmp_path / f"gap-{recorded}", device_id="inverter_home",
            clock=clock)
        service = _FakeOwnerService(health, snapshot, status)
        service.start()

        def advance_gap(_epoch, *, svc=service, _recorded=recorded,
                        _start=start):
            updated_snapshot = copy.deepcopy(svc.snapshot)
            updated_status = copy.deepcopy(svc.status)
            updated_snapshot["sequence"] = 2
            updated_status["sequence"] = 2
            stamp = datetime.fromtimestamp(
                _start + 10.0, timezone.utc).isoformat()
            updated_snapshot.update({
                "generated_at": stamp,
                "cycle_started_at": stamp,
                "cycle_completed_at": stamp,
            })
            _refresh_block_timestamps(updated_snapshot, stamp)
            updated_status["generated_at"] = stamp
            if _recorded:
                updated_snapshot["communication_outcome"] = "partial_failure"
                updated_status["communication_outcome"] = "partial_failure"
                block = updated_snapshot["blocks"]["load_total"]
                block.update({
                    "outcome": "communication_error",
                    "fresh": False,
                    "raw_words": None,
                    "error": "synthetic communication loss",
                    "error_category": "communication_error",
                })
            svc.snapshot = updated_snapshot
            svc.status = updated_status

        clock.on_sleep = advance_gap
        try:
            target = OwnerObservationTarget(
                device_id="inverter_home", base_url=service.url,
                pid=os.getpid(), watch_paths=(tmp_path,))
            summary = run_observation(
                ObservationOptions(
                    base_url="", run_dir=tmp_path / f"run-gap-{recorded}",
                    duration_seconds=10.0, interval_seconds=10.0,
                    profile="custom",
                    architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                    owners=(target,), thresholds=_thresholds(
                        interval_s=10.0, max_collector_gap_s=15.0,
                        max_cycle_gap_s=2.0,
                        require_recovery_validation=False,
                        require_target_pid=False,
                        require_process_metrics=False),
                    validate_recovery=False),
                clock=clock, sleep=clock.sleep)
            gaps = summary["measurement"]["gaps"]
            assert gaps, (recorded, summary["failures"])
            if recorded:
                assert gaps[0]["classification"] == (
                    "recorded_communication_failure")
                assert not any(item.startswith(
                    "unexplained_measurement_gaps")
                    for item in summary["failures"])
            else:
                assert gaps[0]["classification"] == "unexplained"
                assert summary["ok"] is False
                assert any(item.startswith("unexplained_measurement_gaps")
                           for item in summary["failures"])
        finally:
            service.stop()


def test_owner_harness_resource_and_recovery_failures_fail_closed(
        tmp_path, monkeypatch):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    corrupt_checkpoint = tmp_path / "energy_state.json"
    corrupt_checkpoint.write_text("{not-json", encoding="utf-8")
    corrupt_checkpoint.chmod(0o600)
    corrupt_db = tmp_path / "summaries.sqlite3"
    corrupt_db.write_bytes(b"not a sqlite database")
    corrupt_db.chmod(0o600)
    target = OwnerObservationTarget(
        device_id="inverter_home", base_url=service.url,
        pid=None,
        databases=(corrupt_db,),
        watch_paths=(tmp_path,),
        checkpoint_path=corrupt_checkpoint,
    )
    monkeypatch.setattr(
        acceptance_module, "_read_process_metrics", lambda _pid: None)
    try:
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-recovery",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0,
                    require_target_pid=True,
                    require_process_metrics=True,
                    require_recovery_validation=True),
                validate_recovery=True),
            clock=clock, sleep=clock.sleep)
        failures = summary["failures"]
        assert summary["ok"] is False
        assert "target_pid_not_configured:inverter_home" in failures
        assert any(item.startswith("process_resource_metrics_missing")
                   for item in failures)
        assert "recovery_start_validation_failed" in failures
        assert "recovery_end_validation_failed" in failures
        assert summary["recovery"]["start"]["ok"] is False
        assert summary["recovery"]["start"]["checkpoints"][0]["ok"] is False
    finally:
        service.stop()
    # Direct checkpoint validation accepts a real checkpoint and rejects corrupt.
    valid_clock = ArchitectureClock(time.time())
    _dir, _config, owner = _ari_owner_config(tmp_path / "valid", valid_clock)
    try:
        checkpoint = Path(owner.config.state_dir) / "energy_state.json"
        summary_db = Path(owner.config.state_dir) / "summaries.sqlite3"
        valid = validate_recovery_state(
            [summary_db],
            checkpoints=[{"device_id": "inverter_home",
                          "path": checkpoint}])
        assert valid["ok"] is True
        assert valid["checkpoints"][0]["ok"] is True
        corrupt = validate_recovery_state(
            checkpoints=[{"device_id": "inverter_home",
                          "path": corrupt_checkpoint}])
        assert corrupt["ok"] is False
        assert corrupt["checkpoints"][0]["ok"] is False
    finally:
        owner.close()


def test_owner_config_loader_and_cli_wiring(tmp_path, capsys):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    token = tmp_path / "owner.token"
    token.write_text("owner-token", encoding="utf-8")
    token.chmod(0o600)
    config_path = tmp_path / "owners.json"
    config_path.write_text(json.dumps({
        "contract": "ari_sofar_acceptance_owners_v1",
        "owners": [{
            "device_id": "inverter_home",
            "url": service.url,
            "token_file": "owner.token",
            "host_label": "ARI Omarchy",
            "pid": os.getpid(),
            "watch_paths": ["."],
        }],
        "viewer": {"url": "http://127.0.0.1:8788"},
    }), encoding="utf-8")
    config_path.chmod(0o600)
    targets, viewer = load_owner_config(config_path)
    try:
        assert len(targets) == 1
        assert targets[0].device_id == "inverter_home"
        assert targets[0].token_file == token
        assert targets[0].watch_paths == (tmp_path.resolve(),)
        assert viewer["url"] == "http://127.0.0.1:8788"
        duplicate = tmp_path / "duplicate.json"
        duplicate.write_text(json.dumps({"owners": [
            {"device_id": "inverter_home", "url": service.url},
            {"device_id": "inverter_home", "url": service.url},
        ]}), encoding="utf-8")
        duplicate.chmod(0o600)
        with pytest.raises(AcceptanceError, match="duplicate"):
            load_owner_config(duplicate)
        thresholds_path = tmp_path / "thresholds.json"
        thresholds_path.write_text(json.dumps(_thresholds(
            interval_s=10.0, require_recovery_validation=False,
            require_target_pid=False, require_process_metrics=False,
            require_measurement_database=False)),
            encoding="utf-8")
        thresholds_path.chmod(0o600)
        assert acceptance_main([
            "observe", "--owner-config", str(config_path),
            "--profile", "custom", "--duration-seconds", "0.01",
            "--interval", "10.0", "--run-dir", str(tmp_path / "cli-run"),
            "--thresholds", str(thresholds_path),
            "--no-recovery-validation",
        ]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True, payload["failures"]
        assert payload["architecture"] == ARCHITECTURE_OWNER_SNAPSHOTS
        assert payload["owners"]["inverter_home"]["snapshot_samples"] == 1
        assert acceptance_main([
            "validate", "--run-dir", str(tmp_path / "cli-run")]) == 0
        validated = json.loads(capsys.readouterr().out)
        assert validated["ok"] is True
        assert validated["owners"]["inverter_home"]["snapshot_samples"] == 1
        # Owner configuration is immutable on resume.
        with pytest.raises(AcceptanceError, match="changed owners"):
            run_observation(
                ObservationOptions(
                    base_url="", run_dir=tmp_path / "cli-run",
                    duration_seconds=0.01, interval_seconds=10.0,
                    profile="custom",
                    architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                    owners=(OwnerObservationTarget(
                        device_id="inverter_home", base_url=service.url,
                        token_file=token, host_label="Changed",
                        pid=os.getpid(),
                        watch_paths=(tmp_path,)),),
                    thresholds=_thresholds(
                        interval_s=10.0,
                        require_recovery_validation=False,
                        require_target_pid=False,
                        require_process_metrics=False,
                        require_measurement_database=False),
                    validate_recovery=False, resume=True),
                clock=clock, sleep=clock.sleep)
    finally:
        service.stop()


def test_owner_harness_classifies_annotated_owner_gap_and_energy_decrease(
        tmp_path):
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.status["recording"]["energy"]["counters"][
        "integrated_battery_charge_wh"]["value_wh"] = 5.0
    service.start()

    def advance(_epoch):
        updated_snapshot = copy.deepcopy(service.snapshot)
        updated_status = copy.deepcopy(service.status)
        updated_snapshot["sequence"] = 2
        updated_status["sequence"] = 2
        stamp = datetime.fromtimestamp(start + 10.0, timezone.utc).isoformat()
        updated_snapshot.update({
            "generated_at": stamp,
            "cycle_started_at": stamp,
            "cycle_completed_at": stamp,
        })
        _refresh_block_timestamps(updated_snapshot, stamp)
        updated_status["generated_at"] = stamp
        updated_status["recording"]["energy"]["counters"][
            "integrated_battery_charge_wh"]["value_wh"] = 2.0
        service.snapshot = updated_snapshot
        service.status = updated_status

    clock.on_sleep = advance
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-annotated",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=2.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                annotations=({
                    "start": datetime.fromtimestamp(
                        start - 1.0, timezone.utc).isoformat(),
                    "end": datetime.fromtimestamp(
                        start + 20.0, timezone.utc).isoformat(),
                    "cause": "authorized maintenance",
                },),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True, summary["failures"]
        gaps = summary["measurement"]["gaps"]
        assert gaps and gaps[0]["classification"] == (
            "external:authorized maintenance")
        energy = summary["owners"]["inverter_home"]["energy"]
        assert energy["decreases"] == []
        assert energy["classified_decreases"]
        assert energy["classified_decreases"][0]["classification"] == (
            "external:authorized maintenance")
        assert summary["measurement"]["violations"]["energy_continuity"] == 0
    finally:
        service.stop()


def test_owner_harness_validates_dual_pcu_attribution_fail_closed(tmp_path):
    from test_pcu_dual_acquisition import _advance, _dual_owner
    from test_shared_acquisition import FakeClock

    class DualFakeClock(FakeClock):
        pass

    dual_clock = DualFakeClock(
        base=datetime.fromtimestamp(time.time() - 150.0, timezone.utc))
    owner, _transport, _authority, dual_clock = _dual_owner(
        tmp_path / "dual-owner", clock=dual_clock)
    try:
        snapshot = copy.deepcopy(_advance(owner, dual_clock, 150.0))
        status = copy.deepcopy(owner.status())
    finally:
        owner.close()
    health = {
        "contract": LOCAL_OWNER_SNAPSHOT_CONTRACT,
        "service": "ari-sofar-local-acquisition",
        "service_version": __version__,
        "status": "ok",
        "read_only": True,
        "physical_write_capability": False,
    }
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    clock = ArchitectureClock(time.time())
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        thresholds = _thresholds(
            interval_s=10.0, require_recovery_validation=False,
            require_target_pid=False, require_process_metrics=False,
            require_measurement_database=False)
        clean = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-dual-clean",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert clean["ok"] is True, clean["failures"]
        assert clean["measurement"]["violations"]["pcu_attribution"] == 0
        # Unresolved dual restoration obligation fails closed.
        bad = copy.deepcopy(snapshot)
        bad["pcu_dual"]["restoration"] = {
            "required": True, "verified": False,
            "status": "restore_pending", "blocked_reason": None,
        }
        service.snapshot = bad
        failed_clock = ArchitectureClock(time.time())
        failed = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-dual-bad",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=failed_clock, sleep=failed_clock.sleep)
        assert failed["ok"] is False
        assert any(item.startswith("pcu_attribution_violations")
                   for item in failed["failures"])
    finally:
        service.stop()


def test_owner_harness_summary_contract_and_no_viewer_uptime_gate(tmp_path):
    # A configured Viewer that is never reachable must not fail owner
    # acceptance, and the summary stays architecture-identifiable.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-viewer-down",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), viewer_url="http://127.0.0.1:9",
                thresholds=_thresholds(
                    interval_s=10.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True, summary["failures"]
        assert summary["viewer"]["configured"] is True
        assert summary["viewer"]["available_samples"] == 0
        assert summary["viewer"]["unavailable_samples"] == (
            summary["observation"]["samples"])
        assert summary["owners"]["inverter_home"]["snapshot_samples"] == (
            summary["observation"]["samples"])
        assert summary["contract"].endswith("summary_v1")
    finally:
        service.stop()


def test_owner_harness_gates_essential_failures_and_accepts_mask_skips(tmp_path):
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    # Capability skip outcome is legitimate and must not be an essential failure.
    skip_snapshot = copy.deepcopy(snapshot)
    # A legitimate mask exception carries a fresh self-bit-valid mask whose
    # words actually declare the target address unsupported (bit 0x0514 clear).
    skip_mask = copy.deepcopy(
        skip_snapshot["blocks"]["load_l2"]["capability_mask"])
    skip_mask.update({
        "raw_words": [0xFFFF, 0xFFFF, 0xFFEF, 0xFFFF],
        "words_valid": True,
        "self_bits_valid": True,
        "fresh": True,
        "supported_addresses": [],
        "unsupported_addresses": [0x0514],
        "partial": False,
    })
    skip_snapshot["blocks"]["load_l2"].update({
        "outcome": "unsupported_by_mask",
        "fresh": False,
        "raw_words": None,
        "error": "load phase unsupported by capability mask",
        "error_category": "unsupported_by_mask",
        "capability_status": "unsupported",
        "capability_mask": skip_mask,
        "last_success": None,
    })
    service = _FakeOwnerService(health, skip_snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        thresholds = _thresholds(
            interval_s=10.0, require_recovery_validation=False,
            require_target_pid=False, require_process_metrics=False,
            require_measurement_database=False)
        clean = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-mask-skip",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert clean["ok"] is True, clean["failures"]
        assert clean["owners"]["inverter_home"][
            "essential_failure_samples"] == 0
    finally:
        service.stop()
    # Real essential block failure with partial_failure fails unless annotated.
    bad_status = copy.deepcopy(status)
    bad_status["communication_outcome"] = "partial_failure"
    bad_snapshot = copy.deepcopy(snapshot)
    bad_snapshot["communication_outcome"] = "partial_failure"
    bad_snapshot["blocks"]["battery"].update({
        "outcome": "communication_error",
        "fresh": False,
        "raw_words": None,
        "error": "synthetic timeout",
        "error_category": "communication_error",
        "last_success": None,
    })
    service = _FakeOwnerService(health, bad_snapshot, bad_status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        failed = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-essential-fail",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert failed["ok"] is False
        assert any(item.startswith("unexplained_device_unhealthy_samples")
                   for item in failed["failures"])
        assert failed["owners"]["inverter_home"][
            "essential_failure_samples"] > 0
        annotated = run_observation(
            ObservationOptions(
                base_url="",
                run_dir=tmp_path / "run-essential-fail-annotated",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                annotations=({
                    "start": datetime.fromtimestamp(
                        start - 1.0, timezone.utc).isoformat(),
                    "end": datetime.fromtimestamp(
                        start + 20.0, timezone.utc).isoformat(),
                    "cause": "synthetic external communication outage",
                },),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert annotated["ok"] is True, annotated["failures"]
        assert annotated["devices"]["unhealthy_sample_count"] == 0
        assert annotated["devices"]["classified_unhealthy_samples"]
    finally:
        service.stop()


@pytest.mark.parametrize("endpoint", ["health", "snapshot", "status"])
def test_owner_harness_rejects_non_object_json_responses(tmp_path, endpoint):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    if endpoint == "health":
        service.health = []
    elif endpoint == "snapshot":
        service.snapshot = []
    else:
        service.status = []
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / f"run-bad-{endpoint}",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("owner_protocol_violations")
                   for item in summary["failures"])
        assert summary["owners"]["inverter_home"][
            "violations"]["protocol"] >= 1
    finally:
        service.stop()


def test_owner_harness_rejects_missing_pcu_bracket_identity_and_withheld_raw(
        tmp_path):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    bad = copy.deepcopy(snapshot)
    for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
        check = bad["blocks"][name]["selector_check"]
        check.update({
            "before_raw": None,
            "after_raw": None,
            "selector_before": None,
            "selector_after": None,
            "consistent": True,
            "attribution": None,
            "identity_verified": True,
            "identity_serial_ascii": "ARI-PCU-0001",
        })
        check.pop("selected_identity", None)
        bad["blocks"][name]["selector_check"] = check
    bad["blocks"]["pcu_selector"]["raw_words"] = [99]
    service = _FakeOwnerService(health, bad, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-bad-pcu",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["pcu_attribution"] >= 3
    finally:
        service.stop()
    # Withheld raw words must be integer words of the expected block length.
    withheld = copy.deepcopy(snapshot)
    for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
        block = withheld["blocks"][name]
        raw = block["raw_words"]
        block.update({
            "outcome": "attribution_withheld",
            "fresh": False,
            "raw_words": None,
            "withheld_raw_words": [999999],
            "attribution_withheld": True,
            "error": "synthetic withheld",
            "error_category": "selector_identity_issue",
        })
        check = block["selector_check"]
        check["attribution"] = "withheld"
        check["consistent"] = True
        check["error_category"] = "selector_identity_issue"
        block["selector_check"] = check
    service = _FakeOwnerService(health, withheld, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-bad-withheld",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["pcu_attribution"] >= 1
    finally:
        service.stop()


def test_owner_harness_requires_owner_database_and_checkpoint_for_recovery(
        tmp_path):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-missing-recovery",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0,
                    require_recovery_validation=True,
                    require_target_pid=False,
                    require_process_metrics=False,
                    require_measurement_database=True),
                validate_recovery=True),
            clock=clock, sleep=clock.sleep)
        failures = summary["failures"]
        assert summary["ok"] is False
        assert "measurement_database_not_configured:inverter_home" in failures
        assert "owner_recovery_inputs_missing:inverter_home" in failures
        assert "recovery_validation_not_configured" in failures
    finally:
        service.stop()
    # Malformed checkpoint path returns a fail-closed report instead of raising.
    malformed = validate_recovery_state(
        checkpoints=[{"device_id": "inverter_home", "path": None}])
    assert malformed["ok"] is False
    assert malformed["checkpoints"][0]["ok"] is False


def test_owner_harness_dual_pcu_requires_modules_and_energy(tmp_path):
    from test_pcu_dual_acquisition import _advance, _dual_owner
    from test_shared_acquisition import FakeClock

    dual_clock = FakeClock(
        base=datetime.fromtimestamp(time.time() - 150.0, timezone.utc))
    owner, _transport, _authority, dual_clock = _dual_owner(
        tmp_path / "dual-owner", clock=dual_clock)
    try:
        snapshot = copy.deepcopy(_advance(owner, dual_clock, 150.0))
        status = copy.deepcopy(owner.status())
    finally:
        owner.close()
    health = {
        "contract": LOCAL_OWNER_SNAPSHOT_CONTRACT,
        "service": "ari-sofar-local-acquisition",
        "service_version": __version__,
        "status": "ok",
        "read_only": True,
        "physical_write_capability": False,
    }
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        thresholds = _thresholds(
            interval_s=10.0, require_recovery_validation=False,
            require_target_pid=False, require_process_metrics=False,
            require_measurement_database=False)
        missing_energy = copy.deepcopy(snapshot)
        missing_energy["pcu_dual"].pop("energy", None)
        service.snapshot = missing_energy
        energy_clock = ArchitectureClock(time.time())
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-dual-no-energy",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=energy_clock, sleep=energy_clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("energy_continuity_violations")
                   for item in summary["failures"])
        missing_module = copy.deepcopy(snapshot)
        missing_module["pcu_dual"]["modules"].pop("2", None)
        service.snapshot = missing_module
        module_clock = ArchitectureClock(time.time())
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-dual-no-module",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=module_clock, sleep=module_clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("pcu_attribution_violations")
                   for item in summary["failures"])
        stale = copy.deepcopy(snapshot)
        stale["pcu_dual"]["modules"]["2"].update({
            "fresh": False,
            "status": "stale",
            "last_error": "synthetic stale capture",
        })
        service.snapshot = stale
        stale_clock = ArchitectureClock(time.time())
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-dual-stale",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False),
            clock=stale_clock, sleep=stale_clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("unexplained_device_unhealthy_samples")
                   for item in summary["failures"])
    finally:
        service.stop()


def test_owner_harness_supports_pid_file_restart_and_checkpoint_evidence(
        tmp_path):
    children = [
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        for _ in range(2)
    ]
    pid_file = tmp_path / "owner.pid"
    pid_file.write_text(str(children[0].pid), encoding="utf-8")
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    initial_restart = int(status.get("restart_count", 0) or 0)

    def restart_owner(_epoch):
        pid_file.write_text(str(children[1].pid), encoding="utf-8")
        updated_snapshot = copy.deepcopy(service.snapshot)
        updated_status = copy.deepcopy(service.status)
        updated_snapshot["sequence"] = 2
        updated_status["sequence"] = 2
        stamp = datetime.fromtimestamp(start + 1.0, timezone.utc).isoformat()
        updated_snapshot.update({
            "generated_at": stamp,
            "cycle_started_at": stamp,
            "cycle_completed_at": stamp,
        })
        _refresh_block_timestamps(updated_snapshot, stamp)
        updated_status["generated_at"] = stamp
        updated_status["restart_count"] = initial_restart + 1
        updated_status["recording"]["energy"]["checkpoint_recovery"] = {
            "status": "loaded_v2",
            "event": "energy_checkpoint_restored",
            "severity": "info",
            "reason": "synthetic restarted process restored checkpoint",
        }
        updated_status["recording"]["energy"][
            "checkpoint_schema_loaded"] = "ari_sofar_energy_checkpoint_v2"
        service.snapshot = updated_snapshot
        service.status = updated_status

    clock.on_sleep = restart_owner
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid_file=pid_file, watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-owner-restart",
                duration_seconds=1.0, interval_seconds=1.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=1.0, require_recovery_validation=False,
                    require_target_pid=True, require_process_metrics=True,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True, summary["failures"]
        owner_summary = summary["owners"]["inverter_home"]
        assert len(owner_summary["restarts"]) == 1
        assert owner_summary["restarts"][0]["checkpoint_restored"] is True
        assert owner_summary["restart_count"] == initial_restart + 1
        resource = summary["resources"]["owners"]["inverter_home"]
        segments = resource["process_segments"]
        assert len(segments) == 2
        assert segments[0]["pids"] == [children[0].pid]
        assert segments[1]["pids"] == [children[1].pid]
        assert sorted(resource["process"]["pids"]) == [children[0].pid]
    finally:
        service.stop()
        for child in children:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def test_owner_harness_7d_backup_manifest_and_retention_thresholds(tmp_path):
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    duration = 7 * 24 * 3600.0
    interval = duration

    def advance(epoch):
        stamp = datetime.fromtimestamp(epoch, timezone.utc).isoformat()
        updated_snapshot = copy.deepcopy(service.snapshot)
        updated_status = copy.deepcopy(service.status)
        updated_snapshot.update({
            "sequence": 2,
            "generated_at": stamp,
            "cycle_started_at": stamp,
            "cycle_completed_at": stamp,
        })
        _refresh_block_timestamps(updated_snapshot, stamp)
        updated_status.update({"sequence": 2, "generated_at": stamp})
        service.snapshot = updated_snapshot
        service.status = updated_status

    clock.on_sleep = advance
    retention = tmp_path / "retention-state.json"
    retention.write_text(json.dumps({
        "last_success_at": datetime.fromtimestamp(
            start, timezone.utc).isoformat(),
        "consecutive_failures": 2,
        "backlog": True,
        "last_error": "synthetic retention failure",
    }), encoding="utf-8")
    retention.chmod(0o600)
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions(
                base_url="", run_dir=tmp_path / "run-7d-manifest",
                duration_seconds=duration, interval_seconds=interval,
                profile="7d",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), retention_state=retention,
                thresholds=_thresholds(
                    interval_s=interval,
                    max_collector_gap_s=interval * 2.0,
                    max_cycle_gap_s=interval * 2.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False,
                    require_backup_manifest_for_7d=True),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        failures = summary["failures"]
        assert summary["ok"] is False
        assert "backup_manifest_required_for_7d_acceptance" in failures
        assert any(item.startswith("retention_failure_samples")
                   for item in failures)
        assert summary["resources"]["retention_failure_samples"] >= 1
        assert summary["acceptance_eligible"] is True
    finally:
        service.stop()
