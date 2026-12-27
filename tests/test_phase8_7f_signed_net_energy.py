"""Phase 8.7F signed net-energy consistency regressions (AUD-22).

Synthetic temporary owner services only. No production config/database,
service, serial port, gateway, inverter, physical command or /mnt access.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
import time

from ari_sofar.acceptance import (
    ARCHITECTURE_OWNER_SNAPSHOTS, ObservationOptions, OwnerObservationTarget,
    run_observation,
)
from test_phase8_5c_acceptance import (
    ArchitectureClock, _FakeOwnerService, _captured_payloads, _thresholds,
)
from test_phase8_7c_acceptance_integrity import _advance_owner


def _run_single(tmp_path: Path, service: _FakeOwnerService,
                clock: ArchitectureClock, run_name: str):
    target = OwnerObservationTarget(
        device_id="inverter_home", base_url=service.url,
        pid=os.getpid(), watch_paths=(tmp_path,))
    return run_observation(
        ObservationOptions(
            base_url="", run_dir=tmp_path / run_name,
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


def _seed_battery(counters: dict, *, charge: float, discharge: float,
                  net: float) -> None:
    counters["integrated_battery_charge_wh"]["value_wh"] = charge
    counters["integrated_battery_discharge_wh"]["value_wh"] = discharge
    counters["integrated_battery_net_wh"]["value_wh"] = net


def test_aud22_signed_net_increase_is_validated_in_both_directions(tmp_path):
    # A legitimate signed net increase must match directional components.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "valid-increase", device_id="inverter_home", clock=clock)
    counters = status["recording"]["energy"]["counters"]
    _seed_battery(counters, charge=10.0, discharge=2.0, net=8.0)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def valid_increase(_epoch):
        _advance_owner(service, clock, sequence=2)
        _seed_battery(
            service.status["recording"]["energy"]["counters"],
            charge=12.0, discharge=2.0, net=10.0)

    clock.on_sleep = valid_increase
    try:
        clean = _run_single(
            tmp_path, service, clock, "run-signed-increase-valid")
        assert clean["ok"] is True, clean["failures"]
        energy = clean["owners"]["inverter_home"]["energy"]
        assert energy["increases"] == []
        assert energy["signed_increases_accepted"] >= 1
        assert clean["measurement"]["violations"]["energy_continuity"] == 0
    finally:
        service.stop()

    # An unexplained signed net increase (components unchanged) fails closed.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "bad-increase", device_id="inverter_home", clock=clock)
    counters = status["recording"]["energy"]["counters"]
    _seed_battery(counters, charge=10.0, discharge=2.0, net=8.0)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def bad_increase(_epoch):
        _advance_owner(service, clock, sequence=2)
        _seed_battery(
            service.status["recording"]["energy"]["counters"],
            charge=10.0, discharge=2.0, net=9.0)

    clock.on_sleep = bad_increase
    try:
        failed = _run_single(
            tmp_path, service, clock, "run-signed-increase-bad")
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["energy_continuity"] >= 1
        energy = failed["owners"]["inverter_home"]["energy"]
        assert energy["signed_increases"] == []
        assert any(item["counter"] == "integrated_battery_net_wh"
                   for item in energy["increases"])
        assert any(
            str(item.get("signed_net_inconsistency_reason") or "").startswith(
                ("signed_net_delta_mismatch",
                 "signed_net_component_decreased",
                 "signed_net_component_missing",
                 "signed_net_identity_mismatch"))
            for item in energy["increases"])
    finally:
        service.stop()

    # A net increase claimed while a directional component resets is invalid.
    clock = ArchitectureClock(time.time())
    health, snapshot, status = _captured_payloads(
        tmp_path / "bad-components", device_id="inverter_home", clock=clock)
    counters = status["recording"]["energy"]["counters"]
    _seed_battery(counters, charge=10.0, discharge=2.0, net=8.0)
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def reset_component(_epoch):
        _advance_owner(service, clock, sequence=2)
        _seed_battery(
            service.status["recording"]["energy"]["counters"],
            charge=0.0, discharge=0.0, net=9.0)

    clock.on_sleep = reset_component
    try:
        failed = _run_single(
            tmp_path, service, clock, "run-signed-increase-reset")
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["energy_continuity"] >= 1
        energy = failed["owners"]["inverter_home"]["energy"]
        assert energy["signed_increases"] == []
        assert any(item["counter"] == "integrated_battery_net_wh"
                   for item in energy["increases"])
    finally:
        service.stop()


def test_aud22_pcu_dual_signed_net_increase_is_validated(tmp_path):
    from datetime import datetime, timezone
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
            "service_version": __import__("ari_sofar").__version__,
            "status": "ok",
            "read_only": True,
            "physical_write_capability": False,
        }
        return health, snapshot, status

    clock = ArchitectureClock(time.time())
    health, snapshot, status = captured_dual(tmp_path / "dual-bad-increase")
    service = _FakeOwnerService(health, snapshot, status)
    service.start()

    def bad_pcu_increase(_epoch):
        _advance_owner(service, clock, sequence=int(
            service.snapshot["sequence"]) + 1)
        energy = service.snapshot["pcu_dual"]["energy"]
        charge = float(energy["1"]["charge"]["value_wh"])
        discharge = float(energy["1"]["discharge"]["value_wh"])
        energy["1"]["net"]["value_wh"] = charge - discharge + 1.0

    clock.on_sleep = bad_pcu_increase
    try:
        failed = _run_single(
            tmp_path, service, clock, "run-dual-increase-bad")
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["energy_continuity"] >= 1
        energy = failed["owners"]["inverter_home"]["energy"]
        assert energy["signed_increases"] == []
        assert any(item["counter"] == "pcu_dual:1:net"
                   for item in energy["increases"])
    finally:
        service.stop()
