"""Phase 8.7C acceptance-framework integrity regressions (AUD-13..AUD-17).

All fixtures are synthetic temporary files and loopback HTTP services. No
production config/database/service, serial port, gateway, inverter, physical
command, deployment or /mnt access is used.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time

import pytest

from ari_sofar import __version__
from ari_sofar.acceptance import (
    ARCHITECTURE_OWNER_SNAPSHOTS, OwnerObservationTarget,
    evaluate_run, run_observation,
)
from ari_sofar.ems_controller.events import EventLog
from test_phase8_5c_acceptance import (
    ArchitectureClock, _FakeOwnerService, _captured_payloads, _thresholds,
    _ari_owner_config,
)
from test_ems_autonomous_execution import _controller as _ems_controller


def _owner_events(events_dir: Path, clock: ArchitectureClock):
    log = EventLog(events_dir, fsync=False, wall_clock=clock.wall,
                   monotonic_clock=clock.monotonic)
    return log


def _stamp(clock: ArchitectureClock) -> str:
    return clock.wall().isoformat()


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


def _advance_owner(service: _FakeOwnerService, clock: ArchitectureClock,
                   *, sequence: int, cycle_count: int | None = None,
                   successful: int | None = None,
                   failed: int | None = None) -> tuple[dict, dict]:
    snapshot = copy.deepcopy(service.snapshot)
    status = copy.deepcopy(service.status)
    stamp = _stamp(clock)
    snapshot.update({
        "sequence": sequence,
        "generated_at": stamp,
        "cycle_started_at": stamp,
        "cycle_completed_at": stamp,
    })
    _refresh_block_timestamps(snapshot, stamp)
    for block in snapshot.get("blocks", {}).values():
        if not isinstance(block, dict):
            continue
        provenance = block.get("provenance")
        if block.get("observed_sequence") is None and \
                isinstance(provenance, dict):
            provenance["acquisition_sequence"] = sequence
    status.update({"sequence": sequence, "generated_at": stamp})
    if cycle_count is not None:
        status["cycle_count"] = cycle_count
    if successful is not None:
        status["successful_cycles"] = successful
    if failed is not None:
        status["failed_cycles"] = failed
    service.snapshot = snapshot
    service.status = status
    return snapshot, status


def _single_owner_run(tmp_path: Path, health, snapshot, status, *,
                      run_name: str, clock: ArchitectureClock):
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        return run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / run_name,
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
    finally:
        service.stop()


def ObservationOptions_stub(**kwargs):
    from ari_sofar.acceptance import ObservationOptions
    return ObservationOptions(**kwargs)


# ---------------------------------------------------------------------------
# AUD-13: signed net energy decreases vs genuine counter resets
# ---------------------------------------------------------------------------

def test_aud13_signed_net_decrease_is_legitimate_while_counter_reset_fails(
        tmp_path):
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path, device_id="inverter_home", clock=clock)
    counters = status["recording"]["energy"]["counters"]
    counters["integrated_battery_charge_wh"]["value_wh"] = 10.0
    counters["integrated_battery_discharge_wh"]["value_wh"] = 2.0
    counters["integrated_battery_net_wh"]["value_wh"] = 8.0
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def legitimate_signed_decrease(_epoch):
        _advance_owner(service, clock, sequence=2)
        service.status["recording"]["energy"]["counters"][
            "integrated_battery_charge_wh"]["value_wh"] = 10.0
        service.status["recording"]["energy"]["counters"][
            "integrated_battery_discharge_wh"]["value_wh"] = 5.0
        service.status["recording"]["energy"]["counters"][
            "integrated_battery_net_wh"]["value_wh"] = 5.0

    clock.on_sleep = legitimate_signed_decrease
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        clean = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-signed-net",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert clean["ok"] is True, clean["failures"]
        energy = clean["owners"]["inverter_home"]["energy"]
        assert energy["decreases"] == []
        assert energy["signed_decreases_accepted"] == 1
        assert energy["signed_decreases"][0]["classification"] == (
            "legitimate_signed_net_decrease")
        assert clean["measurement"]["violations"]["energy_continuity"] == 0
    finally:
        service.stop()

    # A genuine net reset (components unchanged) must fail closed.
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path / "reset-net", device_id="inverter_home", clock=clock)
    counters = status["recording"]["energy"]["counters"]
    counters["integrated_battery_charge_wh"]["value_wh"] = 10.0
    counters["integrated_battery_discharge_wh"]["value_wh"] = 2.0
    counters["integrated_battery_net_wh"]["value_wh"] = 8.0
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def net_reset(_epoch):
        _advance_owner(service, clock, sequence=2)
        service.status["recording"]["energy"]["counters"][
            "integrated_battery_net_wh"]["value_wh"] = 0.0

    clock.on_sleep = net_reset
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        failed = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-net-reset",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["energy_continuity"] >= 1
        decreases = failed["owners"]["inverter_home"]["energy"]["decreases"]
        assert any(item["counter"] == "integrated_battery_net_wh"
                   for item in decreases)
        assert any(str(item.get("signed_net_reset_reason") or "").startswith(
            ("signed_net_delta_mismatch",
             "signed_net_component_delta_inconsistent",
             "signed_net_identity_mismatch"))
                   for item in decreases)
    finally:
        service.stop()

    # Resetting all directional components to zero is a genuine reset too.
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path / "reset-all", device_id="inverter_home", clock=clock)
    counters = status["recording"]["energy"]["counters"]
    counters["integrated_battery_charge_wh"]["value_wh"] = 10.0
    counters["integrated_battery_discharge_wh"]["value_wh"] = 2.0
    counters["integrated_battery_net_wh"]["value_wh"] = 8.0
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def reset_all(_epoch):
        _advance_owner(service, clock, sequence=2)
        for name in ("integrated_battery_charge_wh",
                     "integrated_battery_discharge_wh",
                     "integrated_battery_net_wh"):
            service.status["recording"]["energy"]["counters"][
                name]["value_wh"] = 0.0

    clock.on_sleep = reset_all
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        failed = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-reset-all",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["energy_continuity"] >= 3
        assert failed["owners"]["inverter_home"]["energy"][
            "signed_decreases"] == []
    finally:
        service.stop()


def test_aud13_pcu_dual_flattened_energy_signed_net_and_reset(tmp_path):
    from test_pcu_dual_acquisition import _advance, _dual_owner
    from test_shared_acquisition import FakeClock

    def captured_dual(base: Path):
        dual_clock = FakeClock(base=datetime.fromtimestamp(
            time.time() - 150.0, timezone.utc))
        owner, _transport, _authority, dual_clock = _dual_owner(
            base, clock=dual_clock)
        try:
            snapshot = copy.deepcopy(_advance(owner, dual_clock, 150.0))
            status = copy.deepcopy(owner.status())
        finally:
            owner.close()
        health = {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "service": "ari-sofar-local-acquisition",
            "service_version": __version__,
            "status": "ok",
            "read_only": True,
            "physical_write_capability": False,
        }
        return health, snapshot, status

    # Signed PCU net decrease explained by discharge component increase.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = captured_dual(tmp_path / "dual-signed")
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def signed_net_decrease(_epoch):
        _advance_owner(service, clock, sequence=int(
            service.snapshot["sequence"]) + 1)
        # pcu_dual flat/nested raw shape: increase module 1 discharge and
        # reduce net by the same amount; charge stays unchanged.
        energy = service.snapshot["pcu_dual"]["energy"]
        charge = float(energy["1"]["charge"]["value_wh"])
        discharge = float(energy["1"]["discharge"]["value_wh"]) + 2.0
        energy["1"]["discharge"]["value_wh"] = discharge
        energy["1"]["net"]["value_wh"] = charge - discharge

    clock.on_sleep = signed_net_decrease
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        clean = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-dual-signed-net",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert clean["ok"] is True, clean["failures"]
        energy = clean["owners"]["inverter_home"]["energy"]
        assert energy["decreases"] == []
        assert energy["signed_decreases_accepted"] >= 1
        assert "1:net" in energy["snapshot_pcu_dual_counters"]
    finally:
        service.stop()

    # Unexplained PCU net reset (components unchanged) fails closed.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = captured_dual(tmp_path / "dual-reset")
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def net_reset(_epoch):
        _advance_owner(service, clock, sequence=int(
            service.snapshot["sequence"]) + 1)
        service.snapshot["pcu_dual"]["energy"]["1"]["net"][
            "value_wh"] = 0.0

    clock.on_sleep = net_reset
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        failed = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-dual-reset-net",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["energy_continuity"] >= 1
        decreases = failed["owners"]["inverter_home"]["energy"]["decreases"]
        assert any(item["counter"] == "pcu_dual:1:net"
                   for item in decreases)
    finally:
        service.stop()


# ---------------------------------------------------------------------------
# AUD-14: failed acquisition cycles between observer samples
# ---------------------------------------------------------------------------

def test_aud14_failed_cycles_between_samples_use_counters_and_events(tmp_path):
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path / "ok", device_id="inverter_home", clock=clock)
    log = _owner_events(tmp_path / "events-ok" / "events", clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def failed_then_recovered(_epoch):
        _advance_owner(service, clock, sequence=3, cycle_count=3,
                       successful=2, failed=1)
        log.append("block_communication_changed", severity="warning", details={
            "device_id": "inverter_home", "block": "battery",
            "outcome": "communication_error", "fresh": False,
            "previous_outcome": "success", "previous_fresh": True,
            "error_category": "communication_error",
        })
        log.append("block_communication_changed", severity="info", details={
            "device_id": "inverter_home", "block": "battery",
            "outcome": "success", "fresh": True,
            "previous_outcome": "communication_error", "previous_fresh": False,
        })
        service.events = log.read(limit=1000)

    clock.on_sleep = failed_then_recovered
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-failed-recorded",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        # A recorded failure between samples is still detected as an
        # unhealthy/failed cycle episode (zero unexplained failure threshold),
        # unlike a silent sample-level success that would hide it entirely.
        assert summary["ok"] is False
        assert any(item.startswith(
            "unexplained_device_unhealthy_samples")
                   for item in summary["failures"])
        owner = summary["owners"]["inverter_home"]
        cycles = owner["acquisition_cycles"]
        assert cycles["between_sample_failed_cycles"] == 1
        assert cycles["unexplained_failed_cycles"] == 0
        assert cycles["episodes"]
        assert cycles["episodes"][0]["classification"] == (
            "recorded_communication_failure")
        assert cycles["episodes"][0]["failed_delta"] == 1
        assert summary["measurement"]["failed_cycles_between_samples"] == 1
        assert any(item.get("kind") == "failed_acquisition_cycles"
                   for item in summary["measurement"]["classified_events"])
    finally:
        service.stop()

    # Same cumulative failure delta with no retained event evidence fails
    # closed and is reported as an unexplained between-sample failure.
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path / "missing-events", device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def failed_without_event(_epoch):
        _advance_owner(service, clock, sequence=3, cycle_count=3,
                       successful=2, failed=1)

    clock.on_sleep = failed_without_event
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions_stub(
                base_url="",
                run_dir=tmp_path / "run-failed-unexplained",
                duration_seconds=10.0, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, max_collector_gap_s=15.0,
                    max_cycle_gap_s=15.0,
                    require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is False
        assert any(item.startswith("acquisition_continuity_violations")
                   for item in summary["failures"])
        cycles = summary["owners"]["inverter_home"]["acquisition_cycles"]
        assert cycles["between_sample_failed_cycles"] == 1
        assert cycles["unexplained_failed_cycles"] == 1
        assert cycles["episodes"][0]["classification"] == "unexplained"
    finally:
        service.stop()

    # Retained event hash-chain tampering fails closed.
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path / "bad-chain", device_id="inverter_home", clock=clock)
    log = _owner_events(tmp_path / "events-bad" / "events", clock)
    log.append("local_acquisition_started", severity="info", details={})
    rows = log.read(limit=1000)
    rows[0]["details"]["forged"] = True
    service = _FakeOwnerService(health, snapshot, status)
    service.events = rows
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-bad-chain-run",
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
        assert summary["measurement"]["violations"][
            "acquisition_continuity"] >= 1
    finally:
        service.stop()


# ---------------------------------------------------------------------------
# AUD-15: independent required-block, timestamp, freshness, provenance and
# capability-mask validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("case", [
    "missing_required_block",
    "fresh_beyond_max_age",
    "negative_age",
    "capture_after_generated",
    "capture_after_cycle",
    "generated_future",
    "cached_fresh_stale_capture",
    "provenance_session",
    "provenance_transport",
    "provenance_sequence",
    "mask_missing",
    "mask_stale",
    "mask_invalid_self_bits",
    "mask_claims_supported_block_skipped",
    "mask_unknown_with_fresh_mask",
    "mask_supported_addresses_mismatch",
    "mask_forged_block_address",
    "fresh_timestamp_missing",
])
def test_aud15_independent_block_and_mask_validation(tmp_path, case):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / case, device_id="inverter_home", clock=clock)
    bad = copy.deepcopy(snapshot)
    if case == "missing_required_block":
        del bad["blocks"]["battery"]
    elif case == "fresh_beyond_max_age":
        bad["blocks"]["ac"]["age_s"] = 999.0
    elif case == "negative_age":
        bad["blocks"]["ac"]["age_s"] = -1.0
    elif case == "capture_after_generated":
        bad["blocks"]["ac"]["response_received_at"] = (
            "2099-01-01T00:00:00+00:00")
    elif case == "capture_after_cycle":
        bad["blocks"]["ac"]["response_received_at"] = (
            "2099-01-01T00:00:00+00:00")
    elif case == "generated_future":
        bad["generated_at"] = "2099-01-01T00:00:00+00:00"
    elif case == "cached_fresh_stale_capture":
        bad["sequence"] = int(bad.get("sequence") or 0) + 1
        old_stamp = datetime.fromtimestamp(
            time.time() - 100.0, timezone.utc).isoformat()
        bad["blocks"]["battery"]["request_started_at"] = old_stamp
        bad["blocks"]["battery"]["response_received_at"] = old_stamp
    elif case == "provenance_session":
        bad["blocks"]["ac"]["provenance"]["gateway_session_id"] = "other"
    elif case == "provenance_transport":
        bad["blocks"]["ac"]["provenance"]["transport"] = "serial"
    elif case == "provenance_sequence":
        bad["blocks"]["ac"]["provenance"]["acquisition_sequence"] = 999
    elif case == "mask_missing":
        bad["blocks"]["load_l2"]["capability_mask"] = None
    elif case == "mask_stale":
        bad["blocks"]["load_l2"]["capability_mask"]["fresh"] = False
    elif case == "mask_invalid_self_bits":
        bad["blocks"]["load_l2"]["capability_mask"]["raw_words"] = [
            0xFFFF, 0xFFFF, 0xFFFF, 0xFFF0]
    elif case == "mask_claims_supported_block_skipped":
        bad["blocks"]["load_l2"].update({
            "outcome": "unsupported_by_mask", "fresh": False,
            "raw_words": None, "capability_status": "unsupported",
            "error_category": "unsupported_by_mask", "last_success": None,
        })
    elif case == "mask_unknown_with_fresh_mask":
        block = bad["blocks"]["state"]
        block.update({
            "outcome": "capability_unknown", "fresh": False,
            "raw_words": None, "capability_status": "unknown",
            "error_category": "capability_unknown", "last_success": None,
        })
    elif case == "mask_supported_addresses_mismatch":
        bad["blocks"]["load_l2"]["capability_mask"][
            "supported_addresses"] = []
    elif case == "mask_forged_block_address":
        block = bad["blocks"]["load_l2"]
        block.update({
            "address": 0x0540, "outcome": "unsupported_by_mask",
            "fresh": False, "raw_words": None,
            "capability_status": "unsupported",
            "error_category": "unsupported_by_mask", "last_success": None,
        })
        block["capability_mask"]["supported_addresses"] = []
        block["capability_mask"]["unsupported_addresses"] = [0x0540]
    elif case == "fresh_timestamp_missing":
        bad["blocks"]["ac"]["request_started_at"] = None
        bad["blocks"]["ac"]["response_received_at"] = None
    summary = _single_owner_run(
        tmp_path, health, bad, status,
        run_name=f"run-{case}", clock=clock)
    assert summary["ok"] is False, case
    violations = summary["measurement"]["violations"]
    if case.startswith("mask_"):
        assert violations["capability_mask"] >= 1, (case, summary["failures"])
    elif case.startswith("provenance_"):
        assert violations["provenance"] >= 1, (case, summary["failures"])
    elif case in ("fresh_beyond_max_age", "negative_age",
                  "cached_fresh_stale_capture"):
        assert violations["freshness"] >= 1, (case, summary["failures"])
    elif case == "missing_required_block":
        assert violations["protocol"] >= 1, (case, summary["failures"])
        assert summary["owners"]["inverter_home"][
            "missing_required_block_samples"] >= 1
    else:
        assert violations["missing_timestamps"] >= 1, (
            case, summary["failures"])


def test_aud15_valid_unsupported_and_unknown_mask_exceptions_are_accepted(
        tmp_path):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "valid-mask", device_id="inverter_home", clock=clock)
    valid = copy.deepcopy(snapshot)
    mask = copy.deepcopy(valid["blocks"]["load_l2"]["capability_mask"])
    mask.update({
        "raw_words": [0xFFFF, 0xFFFF, 0xFFEF, 0xFFFF],
        "words_valid": True, "self_bits_valid": True, "fresh": True,
        "age_s": 0.0, "max_age_s": 600.0,
        "supported_addresses": [], "unsupported_addresses": [0x0514],
        "partial": False, "reason": None,
    })
    valid["blocks"]["load_l2"].update({
        "outcome": "unsupported_by_mask", "fresh": False, "raw_words": None,
        "error": "unsupported by fresh capability mask",
        "error_category": "unsupported_by_mask",
        "capability_status": "unsupported", "capability_mask": mask,
        "last_success": None,
    })
    summary = _single_owner_run(
        tmp_path, health, valid, status,
        run_name="run-valid-mask", clock=clock)
    assert summary["ok"] is True, summary["failures"]
    assert summary["measurement"]["violations"]["capability_mask"] == 0


# ---------------------------------------------------------------------------
# AUD-16: read-only EMS supervision/ownership/restoration/write history
# ---------------------------------------------------------------------------

class _FakeEmsService:
    def __init__(self, status: dict, execution: dict, events: list[dict],
                 events_envelope: dict):
        self.status = copy.deepcopy(status)
        self.execution = copy.deepcopy(execution)
        self.events = copy.deepcopy(events)
        self.events_envelope = copy.deepcopy(events_envelope)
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
                from urllib.parse import parse_qs, urlparse
                fixture.requests.append(self.path)
                parsed = urlparse(self.path)
                if parsed.path == "/v1/status":
                    self._send(200, fixture.status)
                elif parsed.path == "/v1/execution":
                    self._send(200, fixture.execution)
                elif parsed.path == "/v1/events":
                    query = parse_qs(parsed.query)
                    after = int(query.get("after_sequence", ["0"])[0])
                    limit = int(query.get("limit", ["1000"])[0])
                    rows = [row for row in fixture.events
                            if int(row.get("sequence", 0)) > after][:limit]
                    envelope = dict(fixture.events_envelope)
                    envelope["count"] = len(rows)
                    envelope["events"] = rows
                    self._send(200, envelope)
                else:
                    self._send(404, {"error": "not_found"})

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        server = Server(("127.0.0.1", 0), Handler)
        self.port = int(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.server = server
        self.thread = thread

    def stop(self) -> None:
        server, thread = self.server, self.thread
        self.server = self.thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5.0)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def _captured_ems(tmp_path: Path):
    controller, _gateway, _ownership, _clock = _ems_controller(
        tmp_path / "ems", api_enabled=True)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        status = copy.deepcopy(controller.status())
        execution = copy.deepcopy(controller.published_execution_status())
        events_payload = copy.deepcopy(controller.events(limit=1000))
    finally:
        controller.close()
    return status, execution, events_payload


def _ems_owner_setup(tmp_path: Path, *, with_ems: bool = True):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "local", device_id="inverter_home", clock=clock)
    ems_status, ems_execution, events_payload = _captured_ems(tmp_path)
    owner_id = ems_execution["ownership"]["owner_id"]
    lease_stamp = _stamp(clock)
    gateway_lease = {
        "lease_id": "gw-lease-ems-test",
        "channel": "inverter_1",
        "slave_id": 1,
        "device_id": "inverter_home",
        "firmware": "V120005",
        "protocol_version": "01.36",
        "mode": "autonomous_control",
        "owner_id": owner_id,
        "ttl_s": 30.0,
        "acquired_at": lease_stamp,
        "renewed_at": lease_stamp,
        "remaining_s": 29.9,
    }
    for document in (ems_execution, ems_status["execution"]):
        document["ownership"]["gateway_lease"] = copy.deepcopy(
            gateway_lease)
    status["ownership"]["active"] = True
    status["ownership"]["lease"] = {
        "lease_id": "lease-ems-test",
        "mode": "autonomous_control",
        "owner_id": owner_id,
        "acquired_at": _stamp(clock),
        "renewed_at": _stamp(clock),
        "expires_at": _stamp(clock),
        "ttl_s": 30.0,
        "reason": "autonomous test ownership",
        "write_authority": False,
    }
    status["ownership"]["local_acquisition_allowed"] = True
    status["ownership"]["local_acquisition_paused_for_manual"] = False
    status["ownership"]["write_authority"] = False
    owner_service = _FakeOwnerService(health, snapshot, status)
    owner_service.start()
    ems_service = None
    if with_ems:
        ems_service = _FakeEmsService(
            ems_status, ems_execution, events_payload["events"],
            {key: value for key, value in events_payload.items()
             if key != "events"})
        ems_service.start()
    target = OwnerObservationTarget(
        device_id="inverter_home", base_url=owner_service.url,
        pid=os.getpid(), watch_paths=(tmp_path,),
        ems_url=ems_service.url if ems_service is not None else None)
    return clock, owner_service, ems_service, target


def _run_ems_observation(tmp_path: Path, *, run_name: str,
                         duration: float = 0.01, interval: float = 10.0,
                         clock: ArchitectureClock,
                         service, ems_service, target):
    return run_observation(
        ObservationOptions_stub(
            base_url="", run_dir=tmp_path / run_name,
            duration_seconds=duration, interval_seconds=interval,
            profile="custom",
            architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
            owners=(target,), thresholds=_thresholds(
                interval_s=interval,
                max_collector_gap_s=max(15.0, interval * 2),
                max_cycle_gap_s=max(15.0, interval * 2),
                require_recovery_validation=False,
                require_target_pid=False, require_process_metrics=False,
                require_measurement_database=False),
            validate_recovery=False),
        clock=clock, sleep=clock.sleep)


def test_aud16_ems_supervision_ownership_restoration_and_write_history(
        tmp_path):
    clock, service, ems_service, target = _ems_owner_setup(tmp_path)
    try:
        clean = _run_ems_observation(
            tmp_path, run_name="run-ems-clean", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert clean["ok"] is True, clean["failures"]
        ems = clean["owners"]["inverter_home"]["ems"]
        assert ems["configured"] is True
        assert ems["regulation_confirmed_samples"] >= 1
        assert ems["supervision_healthy_samples"] >= 1
        assert ems["ownership_held_samples"] >= 1
        assert ems["restoration_required_samples"] >= 1
        assert ems["verified_write_events"] >= 2
        assert ems["physical_write_history"]
        assert ems["event_chain_verified"] is True
        assert all(step.get("write_count_boot") in (1, 2)
                   for step in ems["physical_write_history"]
                   if step.get("event") == "autonomous_command_verified")
        assert clean["measurement"]["ems_configured"] == ["inverter_home"]
        assert clean["measurement"]["violations"]["ems_regulation"] == 0
    finally:
        service.stop()
        if ems_service is not None:
            ems_service.stop()

    # Labor / owner without EMS remains applicable=False and clean.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "no-ems", device_id="inverter_lab", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_lab", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path / "no-ems",))
        summary = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-no-ems",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True, summary["failures"]
        ems = summary["owners"]["inverter_lab"]["ems"]
        assert ems["configured"] is False
        assert ems["applicable"] is False
        assert summary["ems"]["inverter_lab"]["configured"] is False
        assert summary["measurement"]["ems_configured"] == []
    finally:
        service.stop()


def test_aud16_tampered_ems_regulation_ownership_restoration_and_writes_fail(
        tmp_path):
    # Regulation confirmation claimed without healthy supervision / ownership.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "reg")
    try:
        for execution in (ems_service.execution,
                          ems_service.status["execution"]):
            execution["regulation_confirmed"] = True
            execution["supervision"]["healthy"] = False
            execution["supervision"]["fresh"] = False
            execution["supervision"]["age_s"] = 999.0
            execution["supervision"]["blockers"] = ["supervision_stale"]
            optional = execution["optional_operation_readiness"]
            optional["regulation_confirmed"] = True
            optional["supervision"] = copy.deepcopy(execution["supervision"])
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-bad-regulation", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_regulation"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Ownership loss while active regulation is claimed fails closed.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "own")
    try:
        execution = ems_service.execution
        execution["ownership"]["held"] = False
        execution["ownership"]["owner_id"] = None
        status_nested = ems_service.status["execution"]
        status_nested["ownership"] = copy.deepcopy(execution["ownership"])
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-bad-ownership", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_regulation"] >= 1
        assert summary["measurement"]["violations"]["ems_ownership"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Restored/unverified restoration failure and unresolved write fail closed.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "rest")
    try:
        for doc in (ems_service.execution, ems_service.status["execution"]):
            doc["restoration_failed"] = True
            doc["restoration_required"] = True
            doc["original_snapshot"]["original"] = {}
            doc["original_snapshot"]["error"] = "digest_mismatch"
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-bad-restoration", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_restoration"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Physical write count advanced without a corresponding retained event.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "writes")
    start = clock.now

    def add_unrecorded_write(epoch):
        _advance_owner(service, clock, sequence=2)
        for doc in (ems_service.execution, ems_service.status["execution"]):
            doc["write_count_boot"] = 3
        ems_service.execution["status_publication"] = copy.deepcopy(
            ems_service.status["status_publication"])

    clock.on_sleep = add_unrecorded_write
    try:
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-bad-writes",
            duration=10.0, interval=10.0, clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"][
            "ems_write_history"] >= 1
        ems = summary["owners"]["inverter_home"]["ems"]
        assert ems["write_count_boot_final"] == 3
        assert ems["write_history_mismatch_samples"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Restoration digest mutation between samples fails closed.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "digest")

    def mutate_digest(_epoch):
        _advance_owner(service, clock, sequence=2)
        for doc in (ems_service.execution, ems_service.status["execution"]):
            doc["original_snapshot"]["digest"] = "a" * 64

    clock.on_sleep = mutate_digest
    try:
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-digest-change",
            duration=10.0, interval=10.0, clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_restoration"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Forged/incomplete original snapshot contents or digest fail closed even
    # when both endpoints agree on a syntactically valid digest.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "orig")
    try:
        for doc in (ems_service.execution, ems_service.status["execution"]):
            doc["original_snapshot"]["original"] = {}
            doc["original_snapshot"]["digest"] = "b" * 64
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-forged-original", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_restoration"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Nested status.execution corruption is validated independently even when
    # the authoritative /v1/execution document remains intact.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "nested")
    try:
        ems_service.status["execution"]["original_snapshot"] = {
            "present": False, "digest": None, "captured_at": None,
            "source": None, "original": None,
            "error": "restoration_snapshot_corrupt",
        }
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-nested-corrupt", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_restoration"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Baseline write history missing the latest counted physical write fails.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "baseline")
    try:
        for doc in (ems_service.execution, ems_service.status["execution"]):
            doc["write_count_boot"] = 3
            doc["max_writes_per_boot"] = 5
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-baseline-history", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_write_history"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # A strictly newer /v1/execution publication may differ from the earlier
    # /v1/status nested publication without false-positive integrity failure.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "newer")
    try:
        ems_service.status["execution"]["write_count_boot"] = 1
        ems_service.status["status_publication"]["sequence"] = 1
        ems_service.status["status_publication"]["evaluated_at"] = (
            "2026-12-24T11:59:59+00:00")
        ems_service.status["status_publication"]["published_at"] = (
            "2026-12-24T11:59:59+00:00")
        summary = _run_ems_observation(
            tmp_path, run_name="run-ems-newer-publication", clock=clock,
            service=service, ems_service=ems_service, target=target)
        assert summary["ok"] is True, summary["failures"]
    finally:
        service.stop()
        ems_service.stop()


# ---------------------------------------------------------------------------
# AUD-17: bounded streaming evaluation and observer restart/resume
# ---------------------------------------------------------------------------

def _write_synthetic_viewer_samples(path: Path, count: int) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for index in range(count):
            epoch = 1_700_000_000.0 + index * 10.0
            sample = {
                "sample": index + 1,
                "timestamp": datetime.fromtimestamp(
                    epoch, timezone.utc).isoformat(),
                "epoch": epoch,
                "errors": [],
                "http": {
                    "requests": {
                        "/api/v1/devices": {
                            "ok": True, "status": 200, "latency_ms": 1.0,
                            "response_bytes": 100,
                            "data": {"devices": [{
                                "id": "inverter_home", "enabled": True,
                                "acquisition_state": "online",
                                "communication_state": "ok"}]},
                        },
                    },
                    "errors": 0, "write_requests": 0, "methods": ["GET"],
                },
                "devices": [{
                    "id": "inverter_home", "enabled": True,
                    "acquisition_state": "online",
                    "communication_state": "ok",
                }],
                "measurement": {
                    "new_cycles": 1, "new_blocks": 1, "new_measurements": 1,
                    "violations": {}, "gaps": [], "db_errors": [],
                    "decode_errors": 0, "storage_errors": 0, "overruns": 0,
                },
                "resources": {
                    "process": {
                        "pid": 1, "rss_bytes": 1000, "threads": 1, "fds": 4,
                    },
                    "filesystems": [{
                        "path": str(path.parent),
                        "available_bytes": 10 ** 9, "total_bytes": 10 ** 9,
                    }],
                    "databases": [],
                },
            }
            handle.write(json.dumps(sample, separators=(",", ":")) + "\n")


def test_aud17_evaluation_streams_bounded_memory_and_resume_continues(
        tmp_path, monkeypatch):
    import tracemalloc
    from ari_sofar.acceptance import (
        ObservationOptions, OBSERVATION_CONTRACT,
    )
    # Bounded-memory streaming evaluation: peak memory must not scale with
    # sample count over a synthetic accelerated observation file.
    peaks = {}
    for count in (1500, 6000):
        run_dir = tmp_path / f"stream-{count}"
        run_dir.mkdir(mode=0o700)
        samples = run_dir / "samples.jsonl"
        _write_synthetic_viewer_samples(samples, count)
        pre = {
            "contract": OBSERVATION_CONTRACT,
            "run_id": f"stream-{count}",
            "profile": "custom",
            "duration_seconds": 1.0,
            "interval_seconds": 10.0,
            "start_epoch": 1_700_000_000.0,
            "planned_end_epoch": 1_700_000_000.0 + count * 10.0,
            "pids": None,
            "base_url": "http://127.0.0.1:8788",
            "architecture": "viewer_sqlite",
            "endpoints": ["/api/v1/devices"],
            "include_device_latest": False,
            "databases": [],
            "watch_paths": [str(run_dir)],
            "annotations": [],
            "thresholds": _thresholds(
                interval_s=10.0, max_collector_gap_s=15.0,
                max_cycle_gap_s=15.0,
                require_managed_revision=False,
                require_version_consistency=False,
                require_process_metrics=False,
                require_recovery_validation=False,
                require_enabled_device=True,
                require_device_latest=False,
                require_target_pid=False),
            "thresholds_sha256": None,
            "validate_recovery": False,
        }
        from ari_sofar.acceptance import _canonical_sha256
        pre["thresholds_sha256"] = _canonical_sha256(pre["thresholds"])
        pre_path = run_dir / "pre-registration.json"
        pre_path.write_text(json.dumps(pre), encoding="utf-8")
        pre_path.chmod(0o600)
        tracemalloc.start()
        try:
            summary = evaluate_run(run_dir, write_summary=False)
        finally:
            _current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
        assert summary["observation"]["samples"] == count
        peaks[count] = peak
    assert peaks[6000] < peaks[1500] * 2.0 + 2 * 1024 * 1024, peaks

    # Observer restart/resume: interrupted run resumes by streaming existing
    # evidence once, preserves sample index and event cursor, and completes.
    start = time.time()
    clock = ArchitectureClock(start)
    health, snapshot, status = _captured_payloads(
        tmp_path / "resume-data", device_id="inverter_home", clock=clock)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        run_dir = tmp_path / "run-resume-interrupted"
        thresholds = _thresholds(
            interval_s=1.0, max_collector_gap_s=5.0, max_cycle_gap_s=5.0,
            require_recovery_validation=False, require_target_pid=False,
            require_process_metrics=False,
            require_measurement_database=False)

        class InterruptRun(Exception):
            pass

        def interrupt_sleep(_seconds):
            raise InterruptRun()

        options = ObservationOptions(
            base_url="", run_dir=run_dir,
            duration_seconds=2.0, interval_seconds=1.0,
            profile="custom",
            architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
            owners=(target,), thresholds=thresholds,
            validate_recovery=False)
        with pytest.raises(InterruptRun):
            run_observation(
                options, clock=clock, sleep=interrupt_sleep)
        lines = (run_dir / "samples.jsonl").read_text().splitlines()
        assert len(lines) == 1
        # Second observer starts after the interrupted gap; resume must keep
        # the pre-registration, sample index and event cursor from sample 1.
        clock.now = start + 1.0
        clock.on_sleep = None
        resumed_clock = ArchitectureClock(clock.now)
        resumed = run_observation(
            ObservationOptions(
                base_url="", run_dir=run_dir,
                duration_seconds=2.0, interval_seconds=1.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=thresholds,
                validate_recovery=False, resume=True),
            clock=resumed_clock, sleep=resumed_clock.sleep)
        assert resumed["ok"] is True, resumed["failures"]
        assert resumed["observation"]["samples"] == 3
        lines = (run_dir / "samples.jsonl").read_text().splitlines()
        assert len(lines) == 3
        assert json.loads(lines[1])["sample"] == 2
        assert json.loads(lines[2])["sample"] == 3
        event_requests = [path for path in service.requests
                          if path.startswith("/v1/events")]
        assert any("after_sequence=0" in path for path in event_requests)
        # Validation re-streams the same single pass and matches summary.
        validated = evaluate_run(run_dir, write_summary=False)
        assert validated["ok"] is True, validated["failures"]
        assert validated["observation"]["samples"] == 3
    finally:
        service.stop()


def test_aud14_baseline_retained_event_page_at_limit_is_not_truncation(
        tmp_path):
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "baseline-page", device_id="inverter_home", clock=clock)
    log = _owner_events(tmp_path / "baseline-events" / "events", clock)
    for index in range(1002):
        log.append("local_acquisition_started", severity="info",
                   details={"index": index})
    service = _FakeOwnerService(health, snapshot, status)
    service.events = log.read(limit=1000)
    service.start()
    try:
        target = OwnerObservationTarget(
            device_id="inverter_home", base_url=service.url,
            pid=os.getpid(), watch_paths=(tmp_path,))
        summary = run_observation(
            ObservationOptions_stub(
                base_url="", run_dir=tmp_path / "run-baseline-page",
                duration_seconds=0.01, interval_seconds=10.0,
                profile="custom",
                architecture=ARCHITECTURE_OWNER_SNAPSHOTS,
                owners=(target,), thresholds=_thresholds(
                    interval_s=10.0, require_recovery_validation=False,
                    require_target_pid=False, require_process_metrics=False,
                    require_measurement_database=False),
                validate_recovery=False),
            clock=clock, sleep=clock.sleep)
        assert summary["ok"] is True, summary["failures"]
        owner = summary["owners"]["inverter_home"]
        assert owner["acquisition_cycles"]["event_count"] == 1000
        assert owner["violations"]["acquisition_continuity"] == 0
    finally:
        service.stop()
