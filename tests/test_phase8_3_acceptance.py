"""Phase 8.3 WP-11 / DEP-11 isolated synthetic acceptance tests.

All fixtures use temporary databases, fake transports and loopback HTTP
fixtures only.  No production database/config/service, serial port, gateway,
network device or hardware is accessed.  Power-loss simulation uses a synthetic
child process against a temporary SQLite store only.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import urllib.parse

import aiohttp
from aiohttp import web
import pytest

from ari_sofar import acceptance as acceptance_module
from ari_sofar.acceptance import (
    AcceptanceError, DEFAULT_THRESHOLDS, OBSERVATION_CONTRACT,
    ObservationOptions, analyze_measurement_database, evaluate_run,
    load_thresholds, main as acceptance_main, run_observation,
    validate_recovery_state,
)
from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.cli import main as cli_main
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
BASE_DEVICE = get_device(
    load_settings(ROOT / "config.example.toml"), "inverter_lab")
DEVICE = replace(BASE_DEVICE, id="synthetic_acceptance",
                 name="SYNTHETIC ACCEPTANCE")


class GoodTransport:
    def __init__(self):
        self.calls = 0

    def read_holding_registers(self, address, count):
        self.calls += 1
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4
            words[5] = 1000
            words[15] = 1000
        return words

    def disconnect(self):
        pass


class FailTransport:
    def __init__(self):
        self.calls = 0

    def read_holding_registers(self, address, count):
        self.calls += 1
        raise ConnectionRefusedError("synthetic communication loss")

    def disconnect(self):
        pass


class SwitchTransport:
    def __init__(self, *, fail_first: int):
        self.fail_remaining = int(fail_first)
        self.good = GoodTransport()
        self.calls = 0

    def read_holding_registers(self, address, count):
        self.calls += 1
        if self.fail_remaining > 0:
            self.fail_remaining -= 1
            raise ConnectionRefusedError("synthetic communication loss")
        return self.good.read_holding_registers(address, count)

    def disconnect(self):
        pass


def _seed_cycle(database: Path, transport=None) -> tuple[str, Store]:
    store = Store(database)
    cycle_id, _blocks, _overrun = acquire_cycle(
        DEVICE, transport or GoodTransport(), CATALOGUE, store)
    return cycle_id, store


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _zero_cursor() -> dict:
    return {
        "cycle_rowid": 0, "block_id": 0, "measurement_id": 0,
        "devices": {},
    }


class FakeClock:
    """Deterministic wall/monotonic clock with an optional sleep callback."""

    def __init__(self, start: float):
        self.now = float(start)
        self.on_sleep = None
        self.sleep_calls = 0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleep_calls += 1
        self.now += max(0.0, float(seconds))
        if self.on_sleep is not None:
            self.on_sleep(self.now)


@contextmanager
def fake_service(*, status_override: dict | None = None):
    requests = []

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

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            requests.append({"method": "GET", "path": path})
            override = (status_override or {}).get(path)
            if override is not None:
                code, payload = override
                self._send(code, payload)
                return
            if path == "/api/v1/version":
                self._send(200, {"version": "0.11.0", "api": "v1"})
            elif path == "/api/v1/application":
                self._send(200, {
                    "running_revision": "a" * 40,
                    "running_branch": "synthetic-branch",
                    "running_dirty": False,
                    "deployment_id": "synthetic-acceptance",
                    "running_version": "0.11.0",
                    "revision_source": "deployment_manifest",
                    "local_repository_revision": "b" * 40,
                })
            elif path == "/api/v1/compatibility":
                self._send(200, {"contract": "synthetic_matrix_v1",
                                 "components": []})
            elif path == "/api/v1/storage":
                self._send(200, {"status": "synthetic", "notices": []})
            elif path == "/api/v1/devices":
                self._send(200, {
                    "devices": [{
                        "id": DEVICE.id,
                        "enabled": True,
                        "transport": "synthetic",
                        "active_interface": "synthetic_iface",
                        "acquisition": {"actual": "online", "error": None},
                        "communication": {
                            "state": "successful_acquisition",
                            "last_success_at": _iso(time.time()),
                        },
                    }],
                    "workers": [DEVICE.id],
                    "invalid_devices": [],
                })
            elif path == f"/api/v1/devices/{DEVICE.id}/latest":
                now = _iso(time.time())
                self._send(200, {
                    "device_id": DEVICE.id,
                    "cycle": {"cycle_id": "synthetic-cycle",
                              "communication_outcome": "success"},
                    "measurements": [{
                        "raw_words": [1000],
                        "request_started_at": now,
                        "response_received_at": now,
                        "decoder_version": "synthetic-decoder",
                        "catalogue_version": CATALOGUE.version,
                        "catalogue_id": CATALOGUE.id,
                    }],
                    "blocks": [{"outcome": "success"}],
                })
            elif path == "/api/v1/system-log/health":
                self._send(200, {"ok": True})
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self):
            requests.append({"method": "POST", "path": self.path})
            self._send(405, {"error": "read_only"})

        def do_PUT(self):
            requests.append({"method": "PUT", "path": self.path})
            self._send(405, {"error": "read_only"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _thresholds(**overrides):
    base = {
        "interval_s": 10.0,
        "http_timeout_s": 1.0,
        "max_api_p95_ms": 1000.0,
        "max_api_max_ms": 5000.0,
        "max_collector_gap_s": 30.0,
        "rss_warmup_s": 0.0,
        "max_rss_growth_ratio": 0.25,
        "max_thread_growth": 10,
        "max_fd_growth": 10,
        "min_free_bytes": 1024,
        "min_free_fraction": 0.0,
        "max_wal_bytes": 64 * 1024 * 1024,
        "max_database_growth_fraction": 1.0,
        "max_database_growth_bytes": 10 * 1024 * 1024,
        "require_managed_revision": True,
        "require_version_consistency": True,
        "require_process_metrics": True,
        "require_recovery_validation": False,
        "require_measurement_database": True,
        "require_enabled_device": True,
        "require_device_latest": True,
        "require_target_pid": False,
        "require_backup_manifest_for_7d": False,
    }
    base.update(overrides)
    return load_thresholds(overrides=base)


# ---------------------------------------------------------------------------
# Acceptance observation harness
# ---------------------------------------------------------------------------

def test_wp11_observation_harness_collects_private_evidence_and_resources(
        tmp_path):
    database = tmp_path / "measurement.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    start = time.time()
    clock = FakeClock(start)
    with fake_service() as (base_url, requests):
        options = ObservationOptions(
            base_url=base_url,
            run_dir=tmp_path / "run-clean",
            duration_seconds=0.3,
            interval_seconds=0.1,
            profile="custom",
            databases=(database,),
            thresholds=_thresholds(
                interval_s=0.1, max_collector_gap_s=5.0,
                require_recovery_validation=True),
            annotations=(),
            validate_recovery=True,
        )
        summary = run_observation(
            options, clock=clock, sleep=clock.sleep)
    assert summary["ok"] is True, summary["failures"]
    assert summary["contract"].endswith("summary_v1")
    assert summary["acceptance_eligible"] is False
    assert summary["observation"]["samples"] >= 3
    assert summary["http"]["errors"] == 0
    assert summary["http"]["running_revision_values"] == ["a" * 40]
    assert summary["http"]["version_values"] == ["0.11.0"]
    assert summary["http"]["running_version_values"] == ["0.11.0"]
    assert summary["read_only_boundary"]["write_requests"] == 0
    assert summary["read_only_boundary"]["get_only"] is True
    assert summary["measurement"]["new_cycles"] == 0  # seeded baseline excluded
    assert summary["resources"]["process_samples"] >= 3
    assert summary["resources"]["process"]["max_rss_bytes"] > 0
    assert str(database) in summary["resources"]["databases"]
    assert summary["recovery"]["start"]["ok"] is True
    assert summary["recovery"]["end"]["ok"] is True
    assert requests and all(item["method"] == "GET" for item in requests)
    # Collector only used local fake base URL, no external/GitHub host.
    assert all(item["path"].startswith("/api/v1/") for item in requests)

    run_dir = tmp_path / "run-clean"
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    for name in ("pre-registration.json", "samples.jsonl",
                 "recovery-start.json", "recovery-end.json", "summary.json"):
        path = run_dir / name
        assert path.is_file()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    pre = json.loads((run_dir / "pre-registration.json").read_text())
    assert pre["contract"] == OBSERVATION_CONTRACT
    assert pre["thresholds_sha256"] == summary["thresholds_sha256"]
    lines = (run_dir / "samples.jsonl").read_text().splitlines()
    assert len(lines) == summary["observation"]["samples"]
    sample = json.loads(lines[0])
    assert sample["http"]["methods"] == ["GET"]
    assert sample["measurement"]["databases"][str(database)]["ok"] is True
    assert sample["resources"]["process"]["pid"] == os.getpid()


def test_wp11_gap_detection_classifies_communication_loss_vs_unexplained(
        tmp_path):
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    # Unexplained gap between two successful cycles.
    db_unexplained = tmp_path / "unexplained.sqlite"
    store = Store(db_unexplained)
    c1, _b, _o = acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
    c2, _b, _o = acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
    for cycle_id, offset in ((c1, 0.0), (c2, 10.0)):
        store.db.execute(
            "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
            (_iso(t0 + offset), _iso(t0 + offset + 1.0), cycle_id))
    store.db.commit()
    store.close()
    report = analyze_measurement_database(
        db_unexplained, cursor=_zero_cursor(), max_gap_s=2.0)
    assert report["ok"] is True
    assert report["new_cycles"] == 2 and report["new_measurements"] > 0
    assert len(report["gaps"]) == 1
    assert report["gaps"][0]["classification"] == "unexplained"
    assert report["gaps"][0]["gap_s"] == 10.0
    assert report["violations"]["provenance"] == 0
    assert report["violations"]["missing_timestamps"] == 0
    assert report["decode_errors"] == 0 and report["storage_errors"] == 0

    # Recorded communication failure around the gap is classified explicitly.
    db_comm = tmp_path / "comm.sqlite"
    store = Store(db_comm)
    c1, _b, _o = acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
    cfail, blocks_fail, _o = acquire_cycle(
        DEVICE, FailTransport(), CATALOGUE, store)
    c3, _b, _o = acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
    assert all(block.outcome != "success" for block in blocks_fail)
    for cycle_id, offset in ((c1, 0.0), (cfail, 10.0), (c3, 11.0)):
        store.db.execute(
            "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
            (_iso(t0 + offset), _iso(t0 + offset + 0.5), cycle_id))
    store.db.commit()
    store.close()
    report = analyze_measurement_database(
        db_comm, cursor=_zero_cursor(), max_gap_s=2.0)
    assert report["ok"] is True
    assert len(report["gaps"]) == 1
    assert report["gaps"][0]["classification"] == (
        "recorded_communication_failure")
    assert report["communication_outcomes"].get("partial_failure") == 1
    assert report["violations"]["failed_block_decode_success"] == 0
    assert report["violations"]["failed_block_has_measurement"] == 0

    # Proactive cap / missing raw evidence is detected fail-closed.
    db_bad = tmp_path / "bad.sqlite"
    store = Store(db_bad)
    cycle_id, _b, _o = acquire_cycle(
        DEVICE, GoodTransport(), CATALOGUE, store)
    store.db.execute(
        "UPDATE blocks SET raw_words_json=NULL WHERE cycle_id=? AND outcome='success'",
        (cycle_id,))
    store.db.commit()
    store.close()
    bad_report = analyze_measurement_database(
        db_bad, cursor=_zero_cursor(), max_gap_s=2.0)
    assert bad_report["ok"] is True
    assert bad_report["violations"]["success_missing_raw"] >= 1


def test_wp11_observation_detects_unexplained_gap_and_fails_summary(tmp_path):
    database = tmp_path / "gaps.sqlite"
    start = time.time()
    clock = FakeClock(start)
    preseed = Store(database)
    c1, _b, _o = acquire_cycle(
        DEVICE, GoodTransport(), CATALOGUE, preseed)
    preseed.db.execute(
        "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
        (_iso(start - 5.0), _iso(start - 4.0), c1))
    preseed.db.commit()
    preseed.close()

    def insert_gap_cycle(epoch):
        writer = Store(database)
        try:
            cycle_id, _b, _o = acquire_cycle(
                DEVICE, GoodTransport(), CATALOGUE, writer)
            writer.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (_iso(epoch), _iso(epoch + 0.1), cycle_id))
            writer.db.commit()
        finally:
            writer.close()

    clock.on_sleep = insert_gap_cycle
    with fake_service() as (base_url, _requests):
        options = ObservationOptions(
            base_url=base_url,
            run_dir=tmp_path / "run-gap",
            duration_seconds=20.0,
            interval_seconds=10.0,
            profile="custom",
            databases=(database,),
            thresholds=_thresholds(
                interval_s=10.0, max_collector_gap_s=15.0),
            validate_recovery=False,
        )
        summary = run_observation(
            options, clock=clock, sleep=clock.sleep)
    assert summary["ok"] is False
    assert any(item.startswith("unexplained_measurement_gaps")
               for item in summary["failures"])
    assert summary["measurement"]["unexplained_gap_count"] >= 1
    assert summary["measurement"]["gaps"][0]["classification"] == "unexplained"
    # An explicitly annotated external outage is classified, not unexplained.
    annotated = evaluate_run(
        tmp_path / "run-gap",
        annotations=[{
            "start": _iso(start - 10.0), "end": _iso(start + 40.0),
            "cause": "synthetic_external_outage",
        }],
        write_summary=False)
    assert annotated["ok"] is True, annotated["failures"]
    assert any(
        gap["classification"] == "external:synthetic_external_outage"
        for gap in annotated["measurement"]["gaps"])
    assert annotated["measurement"]["unexplained_gap_count"] == 0


def test_wp11_accelerated_72h_and_seven_day_profiles(tmp_path):
    for profile, duration, interval in (
            ("72h", 72 * 3600.0, 7200.0),
            ("7d", 7 * 24 * 3600.0, 7200.0)):
        database = tmp_path / f"{profile}.sqlite"
        _cycle, store = _seed_cycle(database)
        store.close()
        clock = FakeClock(time.time())
        def insert_cycle(epoch):
            writer = Store(database)
            try:
                cycle_id, _b, _o = acquire_cycle(
                    DEVICE, GoodTransport(), CATALOGUE, writer)
                writer.db.execute(
                    "UPDATE cycles SET started_at=?,completed_at=? "
                    "WHERE cycle_id=?",
                    (_iso(epoch), _iso(epoch + 0.1), cycle_id))
                writer.db.commit()
            finally:
                writer.close()

        clock.on_sleep = insert_cycle
        thresholds = _thresholds(
            interval_s=interval,
            max_collector_gap_s=interval * 2.0,
            max_cycle_gap_s=interval * 2.0,
            max_rss_growth_ratio=5.0,
            max_thread_growth=50,
            max_fd_growth=50,
            require_recovery_validation=True)
        with fake_service() as (base_url, requests):
            summary = run_observation(
                ObservationOptions(
                    base_url=base_url,
                    run_dir=tmp_path / f"run-{profile}",
                    duration_seconds=duration,
                    interval_seconds=interval,
                    profile=profile,
                    databases=(database,),
                    thresholds=thresholds,
                    validate_recovery=True,
                ),
                clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True, (profile, summary["failures"])
        assert summary["acceptance_eligible"] is True
        assert summary["observation"]["samples"] == int(duration // interval) + 1
        assert summary["observation"]["observed_seconds"] == duration
        assert all(item["method"] == "GET" for item in requests)
        assert summary["recovery"]["end"]["ok"] is True


def test_wp11_observation_pre_registration_immutable_and_cli_validate(
        tmp_path, capsys):
    database = tmp_path / "resume.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    clock = FakeClock(time.time())
    run_dir = tmp_path / "run-resume"
    thresholds = _thresholds(interval_s=10.0, max_collector_gap_s=15.0)
    with fake_service() as (base_url, requests):
        options = ObservationOptions(
            base_url=base_url,
            run_dir=run_dir,
            duration_seconds=0.01,
            interval_seconds=10.0,
            profile="custom",
            databases=(database,),
            thresholds=thresholds,
            validate_recovery=False,
        )
        summary = run_observation(options, clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True
        before_count = len(requests)
        pre_before = (run_dir / "pre-registration.json").read_bytes()
        samples_before = (run_dir / "samples.jsonl").read_bytes()
        original_samples = summary["observation"]["samples"]
        # Changing thresholds after start must be refused; pre-registration stays
        # immutable and evidence unchanged.
        changed = _thresholds(interval_s=10.0, max_collector_gap_s=15.0,
                              max_unexplained_gaps=999)
        with pytest.raises(AcceptanceError, match="thresholds differ"):
            run_observation(
                ObservationOptions(
                    base_url=base_url, run_dir=run_dir,
                    duration_seconds=0.01, interval_seconds=10.0,
                    profile="custom", databases=(database,),
                    thresholds=changed, validate_recovery=False,
                    resume=True),
                clock=clock, sleep=clock.sleep)
        assert len(requests) == before_count
        # Changing another pre-registered field is also refused.
        with pytest.raises(AcceptanceError, match="watch_paths"):
            run_observation(
                ObservationOptions(
                    base_url=base_url, run_dir=run_dir,
                    duration_seconds=0.01, interval_seconds=10.0,
                    profile="custom", databases=(database,),
                    watch_paths=(database,), thresholds=thresholds,
                    validate_recovery=False, resume=True),
                clock=clock, sleep=clock.sleep)
        assert len(requests) == before_count
        # Resuming a completed run is idempotent and makes no new requests.
        resumed = run_observation(
            ObservationOptions(
                base_url=base_url, run_dir=run_dir,
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom", databases=(database,),
                thresholds=thresholds, validate_recovery=False,
                resume=True),
            clock=clock, sleep=clock.sleep)
        assert resumed["ok"] is True
        assert resumed["observation"]["samples"] == original_samples
        assert len(requests) == before_count
        assert (run_dir / "pre-registration.json").read_bytes() == pre_before
        assert (run_dir / "samples.jsonl").read_bytes() == samples_before
    # CLI validate recomputes the same result without mutating evidence.
    assert acceptance_main(["validate", "--run-dir", str(run_dir)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["thresholds_sha256"] == summary["thresholds_sha256"]
    # CLI integration through the main package entry point.
    assert cli_main(["acceptance", "recovery", "--database", str(database)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["databases"][0]["store_kind"] == "measurement"


def test_wp11_observation_fails_on_unexplained_http_5xx(tmp_path):
    database = tmp_path / "http5xx.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    clock = FakeClock(time.time())
    with fake_service(status_override={
            "/api/v1/storage": (503, {"error": "synthetic outage"})}
    ) as (base_url, _requests):
        summary = run_observation(
            ObservationOptions(
                base_url=base_url,
                run_dir=tmp_path / "run-5xx",
                duration_seconds=0.01,
                interval_seconds=10.0,
                profile="custom",
                databases=(database,),
                thresholds=_thresholds(interval_s=10.0,
                                       max_collector_gap_s=15.0),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
    assert summary["ok"] is False
    assert any(item.startswith("unexplained_http_5xx")
               for item in summary["failures"])
    assert summary["http"]["server_errors"] >= 1
    assert summary["http"]["errors"] >= 1


def test_wp11_recovery_validation_harness_detects_corrupt_schema(tmp_path):
    database = tmp_path / "recovery.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    good = validate_recovery_state([database])
    assert good["ok"] is True
    assert good["databases"][0]["store_kind"] == "measurement"
    # Remove a required additive index; strict schema validation must fail.
    with sqlite3.connect(database) as connection:
        connection.execute("DROP INDEX cycles_device_time")
        connection.commit()
    bad = validate_recovery_state([database])
    assert bad["ok"] is False
    assert any("sqlite_recovery_check_failed" in item
               for item in bad["errors"])
    assert acceptance_main(["recovery", "--database", str(database)]) == 2


def test_wp11_cursor_detects_rowid_reuse_and_clears_stale_device_gap(
        tmp_path):
    database = tmp_path / "reuse.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    first = analyze_measurement_database(
        database, cursor=_zero_cursor(), max_gap_s=10.0)
    assert first["ok"] is True and first["new_cycles"] == 1
    cursor = first["cursor"]
    assert cursor["cycle_anchor"] is not None
    # Simulate retention emptying the tables; SQLite may reuse rowid 1.
    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM measurements")
        connection.execute("DELETE FROM blocks")
        connection.execute("DELETE FROM cycles")
        connection.commit()
    store = Store(database)
    try:
        acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
    finally:
        store.close()
    second = analyze_measurement_database(
        database, cursor=cursor, max_gap_s=10.0)
    assert second["ok"] is True
    assert second["new_cycles"] == 1
    assert second["new_blocks"] >= 1
    assert second["new_measurements"] > 0
    assert second["gaps"] == []
    assert second["violations"]["provenance"] == 0

    # Cursor ahead of a reused rowid also resets without a stale false gap.
    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM measurements")
        connection.execute("DELETE FROM blocks")
        connection.execute("DELETE FROM cycles")
        connection.commit()
    cursor_ahead = {
        "cycle_rowid": 999, "cycle_anchor": {"cycle_id": "old"},
        "block_id": 999, "block_anchor": {"cycle_id": "old",
                                          "request_started_at": "old"},
        "measurement_id": 999,
        "measurement_anchor": {"cycle_id": "old", "name": "old",
                               "response_received_at": "old"},
        "devices": {"synthetic_acceptance": {
            "started_at": _iso(time.time() - 1000),
            "started_epoch": time.time() - 1000,
            "outcome": "success"}},
    }
    store = Store(database)
    try:
        acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
    finally:
        store.close()
    third = analyze_measurement_database(
        database, cursor=cursor_ahead, max_gap_s=10.0)
    assert third["ok"] is True and third["new_cycles"] == 1
    assert third["gaps"] == []


def test_wp11_collector_exception_and_tampered_thresholds_fail_closed(
        tmp_path, monkeypatch, capsys):
    database = tmp_path / "collector.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    clock = FakeClock(time.time())
    original_collect_http = acceptance_module._collect_http
    calls = {"count": 0}

    def fail_second_collector_call(options, *, token):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("synthetic collector failure")
        return original_collect_http(options, token=token)

    monkeypatch.setattr(
        acceptance_module, "_collect_http", fail_second_collector_call)
    with fake_service() as (base_url, _requests):
        summary = run_observation(
            ObservationOptions(
                base_url=base_url,
                run_dir=tmp_path / "run-collector",
                duration_seconds=0.3,
                interval_seconds=0.1,
                profile="custom",
                databases=(database,),
                thresholds=_thresholds(interval_s=0.1,
                                       max_collector_gap_s=5.0),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
    assert summary["ok"] is False
    assert any(item.startswith("unexplained_http_errors")
               for item in summary["failures"])
    assert any(item.get("path") == "collector"
               for item in summary["http"]["unexplained_errors"])

    # Missing/tampered threshold keys produce a fail-closed summary, not crash.
    run_dir = tmp_path / "run-collector"
    pre_path = run_dir / "pre-registration.json"
    pre = json.loads(pre_path.read_text())
    pre["thresholds"].pop("max_api_p95_ms", None)
    pre_path.write_text(json.dumps(pre, indent=2, sort_keys=True))
    tampered = evaluate_run(run_dir, write_summary=False)
    assert tampered["ok"] is False
    assert any(item.startswith("thresholds_")
               for item in tampered["failures"])
    assert acceptance_main(["validate", "--run-dir", str(run_dir)]) == 2
    cli_summary = json.loads(capsys.readouterr().out)
    assert cli_summary["ok"] is False


def test_wp11_run_directory_permissions_and_annotation_overlap_rejected(
        tmp_path, capsys):
    database = tmp_path / "private.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    shared_dir = tmp_path / "shared-run"
    shared_dir.mkdir(mode=0o755)
    shared_dir.chmod(0o755)
    with pytest.raises(AcceptanceError, match="owner-only"):
        run_observation(
            ObservationOptions(
                base_url="http://127.0.0.1:9",
                run_dir=shared_dir,
                duration_seconds=0.01,
                interval_seconds=10.0,
                profile="custom",
                databases=(database,),
                thresholds=_thresholds(interval_s=10.0),
                validate_recovery=False))
    annotations = tmp_path / "overlap.json"
    annotations.write_text(json.dumps([
        {"start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:10:00Z",
         "cause": "outage-a"},
        {"start": "2026-01-01T00:05:00Z", "end": "2026-01-01T00:15:00Z",
         "cause": "outage-b"},
    ]))
    result = acceptance_main([
        "observe", "--url", "http://127.0.0.1:9",
        "--profile", "custom", "--duration-seconds", "0.01",
        "--run-dir", str(tmp_path / "run-overlap"),
        "--annotations", str(annotations),
        "--no-recovery-validation",
    ])
    assert result == 2
    assert "overlap" in capsys.readouterr().err.lower()


def test_wp11_stage2_auto_rollback_marks_prior_blocks_explicit_error(
        tmp_path, monkeypatch):
    database = tmp_path / "stage2-loss.sqlite"
    store = Store(database)
    original = Store.add_measurements
    calls = {"count": 0}

    def fail_second_measurement_batch(self, *args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return original(self, *args, **kwargs)
        # Simulate SQLite auto-rolling back the whole transaction on FULL.
        self.db.rollback()
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(
        Store, "add_measurements", fail_second_measurement_batch)
    try:
        cycle_id, blocks, _overrun = acquire_cycle(
            DEVICE, GoodTransport(), CATALOGUE, store)
        failed = [block for block in blocks
                  if block.storage_outcome != "success"]
        assert len(failed) >= 1
        rows = store.db.execute(
            """SELECT name,decode_outcome,storage_outcome,storage_error
               FROM blocks WHERE cycle_id=?""", (cycle_id,)).fetchall()
        assert any(row[2] != "success" and row[3] for row in rows)
        assert not any(row[1] == "not_attempted" for row in rows)
        assert store.db.execute(
            """SELECT count(*) FROM measurements m JOIN blocks b
               ON b.block_id=m.block_id WHERE m.cycle_id=? AND
               b.storage_outcome NOT IN ('success','legacy_unknown')""",
            (cycle_id,)).fetchone()[0] == 0
    finally:
        store.close()
    analyzed = analyze_measurement_database(
        database, cursor=_zero_cursor(), max_gap_s=3600.0)
    assert analyzed["ok"] is True
    assert analyzed["violations"]["success_decode_not_attempted"] == 0
    assert analyzed["decode_errors"] >= 1 or analyzed["storage_errors"] >= 1


def test_wp11_acceptance_profile_requires_liveness_and_seven_day_backup(
        tmp_path):
    database = tmp_path / "liveness.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    clock = FakeClock(time.time())
    # No new cycles are inserted during this accelerated 7-day profile; it
    # must not be eligible/pass as an acceptance observation.
    with fake_service() as (base_url, _requests):
        summary = run_observation(
            ObservationOptions(
                base_url=base_url,
                run_dir=tmp_path / "run-liveness",
                duration_seconds=7 * 24 * 3600.0,
                interval_seconds=7200.0,
                profile="7d",
                databases=(database,),
                thresholds=_thresholds(
                    interval_s=7200.0,
                    max_collector_gap_s=14400.0,
                    max_cycle_gap_s=14400.0,
                    max_rss_growth_ratio=5.0,
                    max_thread_growth=50,
                    max_fd_growth=50,
                    require_recovery_validation=True,
                    require_backup_manifest_for_7d=True),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
    assert summary["ok"] is False
    failures = set(summary["failures"])
    assert "no_new_acquisition_cycles_observed" in failures
    assert "no_new_measurements_observed" in failures
    assert "backup_manifest_required_for_7d_acceptance" in failures
    assert any(item.startswith("recovery_validation_not_configured")
               for item in failures)


def test_wp11_trailing_acquisition_silence_fails_acceptance(tmp_path):
    database = tmp_path / "trailing.sqlite"
    start = time.time()
    clock = FakeClock(start)
    preseed = Store(database)
    c1, _b, _o = acquire_cycle(
        DEVICE, GoodTransport(), CATALOGUE, preseed)
    preseed.db.execute(
        "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
        (_iso(start), _iso(start + 0.1), c1))
    preseed.db.commit()
    preseed.close()
    inserted = {"done": False}

    def insert_early_cycle(epoch):
        if inserted["done"]:
            return
        inserted["done"] = True
        writer = Store(database)
        try:
            cycle_id, _b, _o = acquire_cycle(
                DEVICE, GoodTransport(), CATALOGUE, writer)
            writer.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? "
                "WHERE cycle_id=?",
                (_iso(epoch), _iso(epoch + 0.1), cycle_id))
            writer.db.commit()
        finally:
            writer.close()

    clock.on_sleep = insert_early_cycle
    with fake_service() as (base_url, _requests):
        summary = run_observation(
            ObservationOptions(
                base_url=base_url,
                run_dir=tmp_path / "run-trailing",
                duration_seconds=100.0,
                interval_seconds=10.0,
                profile="custom",
                databases=(database,),
                thresholds=_thresholds(
                    interval_s=10.0,
                    max_collector_gap_s=30.0,
                    max_cycle_gap_s=15.0),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
    assert summary["ok"] is False
    assert any(item.startswith("unexplained_measurement_gaps")
               for item in summary["failures"])
    assert any(
        gap.get("trailing") is True and
        gap.get("classification") == "unexplained"
        for gap in summary["measurement"]["gaps"])


def test_wp11_mid_run_monitoring_metric_disappearance_fails(
        tmp_path, monkeypatch):
    database = tmp_path / "monitoring.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    retention_state = tmp_path / "retention-state.json"
    retention_state.write_text(json.dumps({
        "last_success_at": _iso(time.time()),
        "consecutive_failures": 0,
        "backlog": False,
        "last_error": None,
    }))
    retention_state.chmod(0o600)
    clock = FakeClock(time.time())
    original_metrics = acceptance_module._filesystem_metrics
    fs_calls = {"count": 0}

    def disappear_after_first(path):
        fs_calls["count"] += 1
        if fs_calls["count"] > 1:
            return None
        return original_metrics(path)

    def delete_retention_after_first_sleep(_epoch):
        if retention_state.exists():
            retention_state.unlink()

    monkeypatch.setattr(
        acceptance_module, "_filesystem_metrics", disappear_after_first)
    clock.on_sleep = delete_retention_after_first_sleep
    with fake_service() as (base_url, _requests):
        summary = run_observation(
            ObservationOptions(
                base_url=base_url,
                run_dir=tmp_path / "run-monitoring-gap",
                duration_seconds=0.3,
                interval_seconds=0.1,
                profile="custom",
                databases=(database,),
                thresholds=_thresholds(
                    interval_s=0.1, max_collector_gap_s=5.0),
                retention_state=retention_state,
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
    assert summary["ok"] is False
    assert any(item.startswith("monitoring_metrics_missing_samples")
               for item in summary["failures"])
    assert any(item.startswith("retention_state_missing_samples")
               for item in summary["failures"])


# ---------------------------------------------------------------------------
# Synthetic failure injection
# ---------------------------------------------------------------------------

def test_wp11_synthetic_communication_loss_and_recovery(tmp_path):
    database = tmp_path / "comm-loss.sqlite"
    store = Store(database)
    transport = SwitchTransport(fail_first=8)
    try:
        # First cycle loses communication after the first failed block.
        fail_id, fail_blocks, _overrun = acquire_cycle(
            DEVICE, transport, CATALOGUE, store)
        assert fail_blocks and all(
            block.outcome != "success" for block in fail_blocks)
        assert all(block.raw is None for block in fail_blocks)
        assert store.db.execute(
            "SELECT communication_outcome FROM cycles WHERE cycle_id=?",
            (fail_id,)).fetchone()[0] != "success"
        assert store.db.execute(
            "SELECT count(*) FROM measurements WHERE cycle_id=?",
            (fail_id,)).fetchone()[0] == 0
        assert store.db.execute(
            """SELECT count(*) FROM blocks WHERE cycle_id=? AND
               decode_outcome='success'""", (fail_id,)).fetchone()[0] == 0
        # Recovery creates a healthy cycle with raw-before-decode evidence.
        transport.fail_remaining = 0
        good_id, good_blocks, _overrun = acquire_cycle(
            DEVICE, transport, CATALOGUE, store)
        assert good_blocks and all(
            block.outcome == "success" for block in good_blocks)
        measurements = store.db.execute(
            "SELECT count(*) FROM measurements WHERE cycle_id=?",
            (good_id,)).fetchone()[0]
        assert measurements > 0
        assert store.db.execute(
            """SELECT count(*) FROM measurements
               WHERE cycle_id=? AND (raw_words_json IS NULL OR
               response_received_at IS NULL OR request_started_at IS NULL)""",
            (good_id,)).fetchone()[0] == 0
    finally:
        store.close()
    report = analyze_measurement_database(
        database, cursor=_zero_cursor(), max_gap_s=3600.0)
    assert report["ok"] is True
    assert report["new_cycles"] == 2
    assert report["communication_outcomes"].get("partial_failure") == 1
    assert report["storage_errors"] == 0
    assert validate_recovery_state([database])["ok"] is True


def test_wp11_synthetic_graceful_restart_preserves_evidence(tmp_path):
    database = tmp_path / "restart.sqlite"
    store = Store(database)
    first, _b, _o = acquire_cycle(
        DEVICE, GoodTransport(), CATALOGUE, store)
    second, _b, _o = acquire_cycle(
        DEVICE, GoodTransport(), CATALOGUE, store)
    store.close()

    # Fresh store/connection simulates a graceful service restart.
    restarted = Store(database)
    try:
        before = restarted.db.execute(
            "SELECT count(*) FROM cycles").fetchone()[0]
        assert before == 2
        third, blocks, _o = acquire_cycle(
            DEVICE, GoodTransport(), CATALOGUE, restarted)
        assert all(block.storage_outcome == "success" for block in blocks)
        cycle_ids = [
            row[0] for row in restarted.db.execute(
                "SELECT cycle_id FROM cycles ORDER BY rowid").fetchall()]
        assert len(cycle_ids) == 3 and len(set(cycle_ids)) == 3
        assert {first, second, third} == set(cycle_ids)
        assert restarted.db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0] > 0
    finally:
        restarted.close()
    report = validate_recovery_state([database], full_check=True)
    assert report["ok"] is True
    assert report["databases"][0]["checks"]["integrity_check"] is True
    assert report["databases"][0]["checks"]["foreign_key_check"] is True
    analyzed = analyze_measurement_database(
        database, cursor=_zero_cursor(), max_gap_s=3600.0)
    assert analyzed["ok"] is True
    assert analyzed["new_cycles"] == 3
    assert analyzed["violations"]["provenance"] == 0


def test_wp11_synthetic_power_loss_sigkill_mid_transaction(tmp_path):
    database = tmp_path / "power-loss.sqlite"
    marker = tmp_path / "in-transaction.marker"
    script = f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT / 'src')!r})
from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import Store

class Good:
    def read_holding_registers(self, address, count):
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4
            words[5] = 1000
            words[15] = 1000
        return words
    def disconnect(self):
        pass

root = Path({str(ROOT)!r})
settings = load_settings(root / 'config.example.toml')
base = get_device(settings, 'inverter_lab')
from dataclasses import replace
device = replace(base, id='synthetic_power_loss', name='SYNTHETIC POWER LOSS')
catalogue = load_catalogue(root / 'registers/sofar_hyd_g3.toml')
store = Store(Path({str(database)!r}))
acquire_cycle(device, Good(), catalogue, store)
print('COMMITTED', flush=True)
with store.transaction():
    store.begin_cycle(
        'uncommitted-power-loss-cycle', device.id,
        '2026-01-01T00:00:00+00:00', catalogue.id, catalogue.version,
        'synthetic-decoder', 'verified')
    print('IN_TRANSACTION', flush=True)
    Path({str(marker)!r}).write_text('in_transaction')
    import time
    time.sleep(60)
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=environment)
    try:
        deadline = time.monotonic() + 20.0
        while not marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate(timeout=5)
                raise AssertionError(
                    f"synthetic power-loss child exited early: "
                    f"{process.returncode}\n{stdout}\n{stderr}")
            time.sleep(0.02)
        assert marker.exists(), "child did not reach uncommitted transaction"
        os.kill(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
        assert process.returncode == -signal.SIGKILL
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()

    recovered = Store(database)
    try:
        cycles = [row[0] for row in recovered.db.execute(
            "SELECT cycle_id FROM cycles").fetchall()]
        assert len(cycles) == 1
        assert "uncommitted-power-loss-cycle" not in cycles
        quick = recovered.db.execute("PRAGMA quick_check").fetchone()[0]
        assert quick == "ok"
        assert recovered.db.execute(
            "PRAGMA foreign_key_check").fetchall() == []
        assert recovered.db.execute(
            "SELECT count(*) FROM blocks WHERE outcome='success' "
            "AND raw_words_json IS NULL").fetchone()[0] == 0
        assert recovered.db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0] > 0
    finally:
        recovered.close()
    report = validate_recovery_state([database], full_check=True)
    assert report["ok"] is True
    analyzed = analyze_measurement_database(
        database, cursor=_zero_cursor(), max_gap_s=3600.0)
    assert analyzed["ok"] is True
    assert analyzed["new_cycles"] == 1
    assert analyzed["violations"]["provenance"] == 0


def test_wp11_synthetic_disk_full_fails_closed_then_recovers(tmp_path):
    database = tmp_path / "disk-full.sqlite"
    store = Store(database)
    try:
        acquire_cycle(DEVICE, GoodTransport(), CATALOGUE, store)
        pages = store.db.execute("PRAGMA page_count").fetchone()[0]
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS synthetic_filler("
            "id INTEGER PRIMARY KEY, body BLOB NOT NULL)")
        store.db.commit()
        store.db.execute(f"PRAGMA max_page_count={pages + 200}")
        filled = 0
        for index in range(10000):
            try:
                store.db.execute(
                    "INSERT INTO synthetic_filler(body) VALUES(?)",
                    (b"x" * 4000,))
                store.db.commit()
                filled += 1
            except sqlite3.OperationalError as exc:
                assert "full" in str(exc).lower()
                store.db.rollback()
                break
        assert filled > 0
        assert store.db.execute("PRAGMA page_count").fetchone()[0] == \
            store.db.execute("PRAGMA max_page_count").fetchone()[0]

        # Acquisition must record the storage failure without fabricating
        # measurements or pretending successful persistence.
        cycle_id, blocks, _overrun = acquire_cycle(
            DEVICE, GoodTransport(), CATALOGUE, store)
        failed_blocks = [block for block in blocks
                         if block.storage_outcome != "success"]
        assert failed_blocks, blocks
        assert any("full" in str(block.storage_error).lower()
                   for block in failed_blocks)
        assert store.db.execute(
            """SELECT count(*) FROM measurements m JOIN blocks b
               ON b.block_id=m.block_id WHERE m.cycle_id=? AND
               b.storage_outcome NOT IN ('success','legacy_unknown')""",
            (cycle_id,)).fetchone()[0] == 0
        assert store.db.execute(
            """SELECT count(*) FROM blocks WHERE cycle_id=? AND
               outcome='success' AND decode_outcome='success' AND
               storage_outcome='success' AND raw_words_json IS NULL""",
            (cycle_id,)).fetchone()[0] == 0

        # Free synthetic capacity and verify the next acquisition recovers.
        store.db.execute("PRAGMA max_page_count=1000000")
        store.db.commit()
        recovered_id, recovered_blocks, _overrun = acquire_cycle(
            DEVICE, GoodTransport(), CATALOGUE, store)
        assert all(
            block.storage_outcome == "success" for block in recovered_blocks)
        assert store.db.execute(
            "SELECT count(*) FROM measurements WHERE cycle_id=?",
            (recovered_id,)).fetchone()[0] > 0
        assert store.db.execute(
            "SELECT count(*) FROM cycles WHERE cycle_id=?",
            (recovered_id,)).fetchone()[0] == 1
    finally:
        store.close()
    report = validate_recovery_state([database])
    assert report["ok"] is True
    analyzed = analyze_measurement_database(
        database, cursor=_zero_cursor(), max_gap_s=3600.0)
    assert analyzed["ok"] is True
    assert analyzed["storage_errors"] >= 1
    assert analyzed["violations"]["provenance"] == 0


def test_wp11_synthetic_concurrent_clients_read_only_gateway(tmp_path):
    database = tmp_path / "concurrent.sqlite"
    _cycle, store = _seed_cycle(database)
    store.close()
    database_digest_before = hashlib.sha256(database.read_bytes()).hexdigest()
    settings = Settings(str(database), "", (DEVICE,))

    async def run():
        app = create_app(
            settings, {DEVICE.id: CATALOGUE}, database, start_workers=False)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        now = datetime.now(timezone.utc)
        start = (now - timedelta(minutes=15)).isoformat()
        end = (now + timedelta(minutes=15)).isoformat()
        device_segment = urllib.parse.quote(DEVICE.id, safe="")
        paths = [
            "/api/v1/version",
            "/api/v1/application",
            "/api/v1/devices",
            "/api/v1/storage",
            "/api/v1/compatibility",
            f"/api/v1/devices/{device_segment}/latest",
            f"/api/v1/devices/{device_segment}/raw",
            f"/api/v1/devices/{device_segment}/history?"
            + urllib.parse.urlencode({
                "channel": "inverter_active_power_total",
                "start": start, "end": end, "limit": 10}),
        ]
        results = []
        errors = []

        async def client(index):
            try:
                async with aiohttp.ClientSession() as session:
                    for round_index in range(3):
                        for path in paths:
                            async with session.get(
                                    base + path,
                                    timeout=aiohttp.ClientTimeout(total=10)
                            ) as response:
                                body_text = await response.text()
                                if response.status != 200:
                                    errors.append(
                                        (path, response.status, body_text[:100]))
                                    continue
                                payload = json.loads(body_text)
                                results.append({
                                    "client": index, "round": round_index,
                                    "path": path, "status": response.status,
                                    "payload": payload,
                                })
            except Exception as exc:  # noqa: BLE001
                errors.append((f"client-{index}", type(exc).__name__, str(exc)))

        await asyncio.gather(*(client(index) for index in range(12)))
        await runner.cleanup()
        return results, errors, base

    results, errors, base = asyncio.run(run())
    assert errors == []
    assert len(results) == 12 * 3 * 8
    assert all(item["status"] == 200 for item in results)
    latest = next(item["payload"] for item in results
                  if item["path"].endswith("/latest"))
    assert latest["measurements"]
    assert all(measurement.get("raw_words") is not None
               for measurement in latest["measurements"])
    version = next(item["payload"] for item in results
                   if item["path"] == "/api/v1/version")
    assert version == {"version": "0.11.0", "api": "v1"}
    # Only the loopback fixture was contacted and reads left DB bytes intact.
    parsed_base = urllib.parse.urlsplit(base)
    assert parsed_base.hostname == "127.0.0.1"
    assert parsed_base.port is not None
    assert hashlib.sha256(database.read_bytes()).hexdigest() == \
        database_digest_before
    assert validate_recovery_state([database])["ok"] is True
