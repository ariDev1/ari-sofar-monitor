"""Phase 8.7F EMS gateway lease validation regressions (AUD-23).

Synthetic loopback owner/EMS fixtures only. No production config/database,
service, serial port, gateway, inverter, physical command or /mnt access.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
import time

from ari_sofar.acceptance import (
    ARCHITECTURE_OWNER_SNAPSHOTS, ObservationOptions, OwnerObservationTarget,
    run_observation,
)
from test_phase8_5c_acceptance import (
    ArchitectureClock, _thresholds,
)
from test_phase8_7c_acceptance_integrity import (
    _advance_owner, _ems_owner_setup,
)


def _set_gateway_lease(service, clock: ArchitectureClock, *,
                       lease_id: str = "gw-lease-1",
                       ttl_s: float = 30.0,
                       renewed_epoch: float | None = None,
                       acquired_epoch: float | None = None,
                       remaining_s: float = 29.9,
                       mode: str = "autonomous_control") -> dict:
    owner_id = service.execution["ownership"]["owner_id"]
    renewed = clock.now if renewed_epoch is None else float(renewed_epoch)
    acquired = (renewed if acquired_epoch is None
                else float(acquired_epoch))
    lease = {
        "lease_id": lease_id,
        "channel": "inverter_1",
        "slave_id": 1,
        "device_id": "inverter_home",
        "firmware": "V120005",
        "protocol_version": "01.36",
        "mode": mode,
        "owner_id": owner_id,
        "ttl_s": float(ttl_s),
        "acquired_at": datetime.fromtimestamp(
            acquired, timezone.utc).isoformat(),
        "renewed_at": datetime.fromtimestamp(
            renewed, timezone.utc).isoformat(),
        "remaining_s": float(remaining_s),
    }
    for document in (service.execution, service.status["execution"]):
        document["ownership"]["gateway_lease"] = copy.deepcopy(lease)
    return lease


def _run_lease_observation(tmp_path: Path, *, clock: ArchitectureClock,
                           service, ems_service, target, run_name: str,
                           duration: float = 0.01,
                           interval: float = 10.0):
    return run_observation(
        ObservationOptions(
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


def test_aud23_gateway_lease_presence_is_required_while_owned(tmp_path):
    clock, service, ems_service, target = _ems_owner_setup(
        tmp_path / "missing")
    _set_gateway_lease(ems_service, clock)
    try:
        for document in (ems_service.execution,
                         ems_service.status["execution"]):
            document["ownership"]["gateway_lease"] = None
        summary = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            run_name="run-missing-gateway-lease")
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_ownership"] >= 1
        ems = summary["owners"]["inverter_home"]["ems"]
        assert ems["gateway_lease_missing_samples"] >= 1
    finally:
        service.stop()
        ems_service.stop()


def test_aud23_gateway_lease_expiration_is_independently_checked(tmp_path):
    # Expired by renewed_at + ttl even if remaining_s is forged positive.
    clock, service, ems_service, target = _ems_owner_setup(
        tmp_path / "expired")
    _set_gateway_lease(
        ems_service, clock, ttl_s=30.0,
        renewed_epoch=clock.now - 31.0,
        acquired_epoch=clock.now - 40.0,
        remaining_s=29.9)
    try:
        summary = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            run_name="run-expired-gateway-lease")
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_ownership"] >= 1
        ems = summary["owners"]["inverter_home"]["ems"]
        assert ems["gateway_lease_expired_samples"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # A valid lease that expires between samples fails closed at the later
    # sample even if the controller still reports ownership held.
    clock, service, ems_service, target = _ems_owner_setup(
        tmp_path / "expires-between")
    _set_gateway_lease(ems_service, clock, ttl_s=5.0)
    try:
        summary = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            duration=10.0, interval=10.0,
            run_name="run-gateway-lease-expires-between")
        assert summary["ok"] is False
        assert summary["measurement"]["violations"]["ems_ownership"] >= 1
    finally:
        service.stop()
        ems_service.stop()


def test_aud23_gateway_lease_renewal_continuity(tmp_path):
    # Continuous same-lease renewal advances renewed_at without regression.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "renew")
    start = clock.now
    _set_gateway_lease(
        ems_service, clock, ttl_s=30.0, acquired_epoch=start)

    def renew_in_time(renewed_epoch):
        _advance_owner(service, clock, sequence=2)
        _set_gateway_lease(
            ems_service, clock, ttl_s=30.0,
            acquired_epoch=start, renewed_epoch=renewed_epoch)

    clock.on_sleep = renew_in_time
    try:
        clean = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            duration=10.0, interval=10.0,
            run_name="run-valid-gateway-renewal")
        assert clean["ok"] is True, clean["failures"]
        ems = clean["owners"]["inverter_home"]["ems"]
        assert ems["gateway_lease_renewals"] >= 1
        assert ems["gateway_lease_renewal_regressions"] == 0
        assert ems["gateway_lease_renewal_gaps"] == 0
    finally:
        service.stop()
        ems_service.stop()

    # Backwards renewal timestamp fails continuity.
    clock, service, ems_service, target = _ems_owner_setup(
        tmp_path / "regress")
    start = clock.now
    _set_gateway_lease(
        ems_service, clock, ttl_s=30.0, acquired_epoch=start)

    def regress_renewal(renewed_epoch):
        _advance_owner(service, clock, sequence=2)
        _set_gateway_lease(
            ems_service, clock, ttl_s=30.0, acquired_epoch=start,
            renewed_epoch=renewed_epoch - 15.0)

    clock.on_sleep = regress_renewal
    try:
        failed = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            duration=10.0, interval=10.0,
            run_name="run-gateway-renewal-regress")
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["ems_ownership"] >= 1
        assert failed["owners"]["inverter_home"]["ems"][
            "gateway_lease_renewal_regressions"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Late renewal after the previous lease expiry is a renewal gap.
    clock, service, ems_service, target = _ems_owner_setup(tmp_path / "gap")
    start = clock.now
    _set_gateway_lease(
        ems_service, clock, ttl_s=5.0, acquired_epoch=start)

    def late_renewal(renewed_epoch):
        _advance_owner(service, clock, sequence=2)
        _set_gateway_lease(
            ems_service, clock, ttl_s=5.0, acquired_epoch=start,
            renewed_epoch=renewed_epoch)

    clock.on_sleep = late_renewal
    try:
        failed = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            duration=10.0, interval=10.0,
            run_name="run-gateway-renewal-gap")
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["ems_ownership"] >= 1
        assert failed["owners"]["inverter_home"]["ems"][
            "gateway_lease_renewal_gaps"] >= 1
    finally:
        service.stop()
        ems_service.stop()

    # Replacing the lease_id without releasing ownership fails continuity.
    clock, service, ems_service, target = _ems_owner_setup(
        tmp_path / "replace")
    _set_gateway_lease(
        ems_service, clock, lease_id="gw-lease-1", ttl_s=30.0)

    def replace_lease(renewed_epoch):
        _advance_owner(service, clock, sequence=2)
        _set_gateway_lease(
            ems_service, clock, lease_id="gw-lease-2", ttl_s=30.0,
            renewed_epoch=renewed_epoch)

    clock.on_sleep = replace_lease
    try:
        failed = _run_lease_observation(
            tmp_path, clock=clock, service=service,
            ems_service=ems_service, target=target,
            duration=10.0, interval=10.0,
            run_name="run-gateway-lease-identity-changed")
        assert failed["ok"] is False
        assert failed["measurement"]["violations"]["ems_ownership"] >= 1
        assert failed["owners"]["inverter_home"]["ems"][
            "gateway_lease_identity_changes"] >= 1
    finally:
        service.stop()
        ems_service.stop()
