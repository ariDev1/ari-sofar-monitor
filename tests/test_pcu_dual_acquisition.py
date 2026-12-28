"""Focused offline synthetic tests for optional automatic dual-PCU telemetry."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time

import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.gateway.config import load_gateway_config
from ari_sofar.local_acquisition.config import load_local_acquisition_config
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_dual import (
    PCU_DUAL_CONTRACT, PcuDualRestorationJournal, PcuDualScheduler,
)
from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import (
    BASE_WORDS, FakeClock, _write_local_config,
)


def _ascii_words(text: str) -> list[int]:
    data = text.encode("ascii").ljust(20, b"\x00")[:20]
    return [(data[index] << 8) | data[index + 1]
            for index in range(0, 20, 2)]


PCU_MODULES = {
    1: {
        "identity": [1] + _ascii_words("ARI-PCU-0001"),
        "state_temperature": [2, 21, 20],
        "electrical": [4015, 533, 10, 10],  # 401.5 V, 53.3 V, 1.0 A, 100 W
    },
    2: {
        "identity": [2] + _ascii_words("ARI-PCU-0002"),
        "state_temperature": [2, 24, 25],
        "electrical": [4009, 535, 20, 20],  # 400.9 V, 53.5 V, 2.0 A, 200 W
    },
}


class DualPcuTransport:
    """Synthetic two-PCU device with selector mirror and fault injection."""

    def __init__(self, clock: FakeClock | None = None):
        self.words = dict(BASE_WORDS)
        self.clock = clock
        self.selector = 1
        self.population = 2
        self.force_population: int | None = None
        self.modules = {
            module: {name: list(words) for name, words in blocks.items()}
            for module, blocks in PCU_MODULES.items()
        }
        self.calls: list[tuple[int, int]] = []
        self.disconnected = False
        self.fail_pcu = False
        self.fail_electrical_after_select_once = False
        self.selector_mismatch_after_select_once = False
        self.selector_mismatch_injected = False
        self.population_outage_windows: list[tuple[float, float]] = []
        self.comm_failure_windows: list[tuple[float, float]] = []

    def read_holding_registers(self, address: int, quantity: int):
        self.calls.append((address, quantity))
        now = float(self.clock.now) if self.clock is not None else None
        if now is not None and any(start <= now < end
                                   for start, end in self.comm_failure_windows) \
                and address >= 0x6000:
            raise TimeoutError("synthetic PCU communication timeout")
        if self.fail_pcu and address >= 0x6000:
            raise TimeoutError("synthetic PCU communication timeout")
        if address == 0x6044:
            if self.selector_mismatch_after_select_once and \
                    self.selector == 2 and not self.selector_mismatch_injected:
                self.selector_mismatch_injected = True
                return [3]
            return [self.selector]
        if address == 0x6004:
            population = 2
            if self.force_population is not None:
                population = int(self.force_population)
            if now is not None and any(start <= now < end
                                       for start, end in self.population_outage_windows):
                population = 1
            return [population]
        if address == 0x6010 and quantity == 11:
            return list(self.modules[self.selector]["identity"])
        if address == 0x6020 and quantity == 3:
            return list(self.modules[self.selector]["state_temperature"])
        if address == 0x602C and quantity == 4:
            if self.fail_electrical_after_select_once and self.selector == 2:
                self.fail_electrical_after_select_once = False
                raise TimeoutError("synthetic electrical read failure")
            return list(self.modules[self.selector]["electrical"])
        if address in (0x6044, 0x6004, 0x6010, 0x6020, 0x602C):
            raise AssertionError(f"unexpected PCU read {address:#x}/{quantity}")
        return [self.words.get(address + offset, 0)
                for offset in range(quantity)]

    def write_multiple_registers(self, *args, **kwargs):
        raise AssertionError("owner transport must not perform writes")

    def disconnect(self):
        self.disconnected = True


class FakeSelectorAuthority:
    """Synthetic narrow selector authority tracking exact FC16 writes."""

    def __init__(self, transport: DualPcuTransport):
        self.transport = transport
        self.calls: list[int] = []
        self.requests: list[str | None] = []
        self.fail_next = False
        self.fail_after_apply_next = False
        self.fail_before_apply_values: set[int] = set()
        self.fail_serial_attempt_values: set[int] = set()

    def write_selector(self, value: int, *, request_id: str | None = None):
        if isinstance(value, bool) or not isinstance(value, int) or value not in (1, 2):
            raise ValueError("selector value must be 1 or 2")
        self.calls.append(int(value))
        self.requests.append(request_id)
        if self.fail_next or int(value) in self.fail_before_apply_values:
            self.fail_before_apply_values.discard(int(value))
            self.fail_next = False
            error = TimeoutError("synthetic selector write timeout")
            error.serial_write_attempted = False
            raise error
        if int(value) in self.fail_serial_attempt_values:
            self.fail_serial_attempt_values.discard(int(value))
            error = TimeoutError("synthetic selector write outcome uncertain")
            error.serial_write_attempted = True
            raise error
        self.transport.selector = int(value)
        if self.fail_after_apply_next:
            self.fail_after_apply_next = False
            error = TimeoutError("synthetic selector write uncertain")
            error.serial_write_attempted = True
            raise error
        return {
            "request_status": "success",
            "outcome": "write_acknowledged_readback_verified",
            "write_acknowledged": True,
            "outcome_unknown": False,
            "serial_transmission": True,
            "physical_transmission": True,
            "readback_raw_words": [int(value)],
            "readback_match": True,
        }


class FakeEmsReadiness:
    """Synthetic EMS execution readiness provider for automatic PCU tests."""

    def __init__(self, ready: bool = True, reason: str = "synthetic_not_ready"):
        self.ready = bool(ready)
        self.reason = reason
        self.calls: list[tuple[str | None, int | None]] = []
        self.check_hook = None

    def check(self, *, expected_owner_id=None, expected_generation=None):
        self.calls.append((expected_owner_id, expected_generation))
        if self.check_hook is not None:
            override = self.check_hook(expected_owner_id, expected_generation)
            if override is not None:
                return override
        if self.ready:
            return {
                "ready": True,
                "blockers": [],
                "details": {
                    "state": "active_regulation",
                    "active_regulation": True,
                    "expected_owner_id": expected_owner_id,
                    "expected_generation": expected_generation,
                    "write_capability": False,
                },
            }
        blocker = f"ems_execution_readiness_not_confirmed:{self.reason}"
        return {
            "ready": False,
            "blockers": [blocker],
            "details": {
                "ready": False,
                "blockers": [blocker],
                "state": self.reason,
                "write_capability": False,
            },
        }


def _dual_config(tmp_path: Path, **overrides):
    tmp_path.mkdir(parents=True, exist_ok=True)
    pcu1 = overrides.pop("pcu1_interval_s", 30.0)
    pcu2 = overrides.pop("pcu2_interval_s", 60.0)
    energy_gap = overrides.pop("energy_max_gap_s", 90.0)
    trial_duration = overrides.pop("trial_duration_s", 0.0)
    max_transactions = overrides.pop("max_selector_transactions", 0)
    max_writes = overrides.pop("max_selector_writes", 0)
    trial_state = overrides.pop("trial_state_file", None)
    path = _write_local_config(tmp_path, **overrides)
    journal = tmp_path / "pcu-dual-restoration.json"
    token = tmp_path / "pcu_telemetry.token"
    token.write_text("auto-selector-token")
    token.chmod(0o600)
    trial_line = (f'trial_state_file = "{trial_state}"\n'
                  if trial_state is not None else "")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"""
[pcu_dual]
enabled = true
pcu1_interval_s = {pcu1}
pcu2_interval_s = {pcu2}
energy_max_gap_s = {energy_gap}
max_consecutive_failures = 3
max_backoff_s = 300.0
trial_duration_s = {trial_duration}
max_selector_transactions = {max_transactions}
max_selector_writes = {max_writes}
continuous_mode = true
{trial_line}journal_file = "{journal}"
command_token_file = "{token}"
""")
    return load_local_acquisition_config(path)


def _dual_owner(tmp_path: Path, clock: FakeClock | None = None, **overrides):
    clock = clock or FakeClock()
    config = _dual_config(tmp_path, **overrides)
    transport = DualPcuTransport(clock)
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    return owner, transport, authority, clock


def _advance(owner, clock, seconds: float, step: float = 1.0):
    cycles = int(round(seconds / step))
    for _ in range(cycles):
        clock.advance(step)
        snapshot = owner.run_cycle()
    return snapshot


def test_pcu_dual_disabled_by_default_and_config_example_is_comment_only(tmp_path):
    directory = tmp_path / "default"
    directory.mkdir()
    config = load_local_acquisition_config(_write_local_config(directory))
    assert config.pcu_dual.enabled is False
    text = open("config.local-acquisition.example.toml", encoding="utf-8").read()
    block = text.split("# [pcu_dual]", 1)[1]
    assert "# enabled = false" in block
    assert "\nenabled = true" not in block
    gateway_text = open("config.gateway.example.toml", encoding="utf-8").read()
    assert '# pcu_telemetry_token_file = "~/.config/ari-sofar-gateway/pcu_telemetry.token"' \
        in gateway_text


def test_pcu_dual_scheduler_reads_both_modules_restores_selector_and_isolates_energy(
        tmp_path):
    owner, transport, authority, clock = _dual_owner(tmp_path)
    try:
        snapshot = _advance(owner, clock, 150.0)
        dual = snapshot["pcu_dual"]
        assert dual["contract"] == PCU_DUAL_CONTRACT and dual["enabled"] is True
        assert dual["modules"]["1"]["serial_ascii"] == "ARI-PCU-0001"
        assert dual["modules"]["2"]["serial_ascii"] == "ARI-PCU-0002"
        assert dual["modules"]["1"]["data"]["electrical"]["lv_power_w"] == 100.0
        assert dual["modules"]["2"]["data"]["electrical"]["lv_power_w"] == 200.0
        assert dual["modules"]["2"]["data"]["calculated_lv_vi_w"] == pytest.approx(107.0)
        assert transport.selector == 1
        assert authority.calls and authority.calls == [2, 1] * (
            len(authority.calls) // 2)
        assert dual["selector_writes"]["attempted"] == len(authority.calls)
        assert dual["selector_writes"]["acknowledged"] == len(authority.calls)
        assert dual["restoration"]["required"] is False
        assert dual["restoration"]["verified"] is True
        assert dual["captures"]["pcu1_success"] >= 4
        assert dual["captures"]["pcu2_success"] >= 2
        # The published owner snapshot must be JSON-serializable after a
        # completed PCU 2 transaction, including its write/restore evidence.
        assert json.loads(json.dumps(snapshot))["pcu_dual"] == dual
        energy = owner.runtime.energy.counters
        assert energy["integrated_pcu_1_lv_charge_wh"]["value_wh"] > 0
        assert energy["integrated_pcu_2_lv_charge_wh"]["value_wh"] > 0
        assert energy["integrated_pcu_1_lv_charge_wh"]["value_wh"] != \
            energy["integrated_pcu_2_lv_charge_wh"]["value_wh"]
        # Every owner cycle keeps essential reads first.
        assert transport.calls[:8] == [
            (0x0480, 62), (0x0584, 6), (0x0604, 6), (0x0500, 4),
            (0x0504, 1), (0x050C, 1), (0x0514, 1), (0x051C, 1)]
        assert snapshot["blocks"]["fault_words_1_18"]["fresh"] is True
        assert snapshot["blocks"]["fault_words_19_30"]["fresh"] is True
        assert snapshot["blocks"]["bms_alarms"]["fresh"] is True
        # Independent freshness expires per module cadence without discarding
        # the last verified values/timestamps.
        stale_clock = clock.now + 200.0
        stale = owner._pcu_dual.snapshot(stale_clock)
        assert stale["modules"]["1"]["fresh"] is False
        assert stale["modules"]["2"]["fresh"] is False
        assert stale["modules"]["1"]["status"] == "stale"
        assert stale["modules"]["2"]["status"] == "stale"
        assert stale["modules"]["2"]["serial_ascii"] == "ARI-PCU-0002"
    finally:
        owner.close()


def test_pcu_dual_energy_uses_actual_samples_and_breaks_missing_gaps():
    integrator = EnergyIntegrator(device_id="inverter_home")
    base = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=base, valid=True, max_gap_s=65.0)
    # Repeated cached snapshots with the same timestamp add zero.
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=base, valid=True, max_gap_s=65.0)
    assert integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == 0.0
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=base + timedelta(seconds=30),
        valid=True, max_gap_s=65.0)
    assert integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(100.0 * 30.0 / 3600.0)
    # A missing/invalid sample breaks continuity; the next valid sample does
    # not bridge across the failed interval.
    before = integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"]
    integrator.record_pcu_module_sample(
        1, None, captured_at=base + timedelta(seconds=60),
        valid=False, max_gap_s=65.0)
    integrator.record_pcu_module_sample(
        1, 100.0, captured_at=base + timedelta(seconds=90),
        valid=True, max_gap_s=65.0)
    assert integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(before)
    # PCU 2 60 s cadence fits the 65 s limit; one missed capture (120 s) does
    # not integrate across the gap.
    integrator.record_pcu_module_sample(
        2, 200.0, captured_at=base, valid=True, max_gap_s=65.0)
    integrator.record_pcu_module_sample(
        2, 200.0, captured_at=base + timedelta(seconds=60),
        valid=True, max_gap_s=65.0)
    pcu2 = integrator.counters["integrated_pcu_2_lv_charge_wh"]["value_wh"]
    assert pcu2 == pytest.approx(200.0 * 60.0 / 3600.0)
    integrator.record_pcu_module_sample(
        2, 200.0, captured_at=base + timedelta(seconds=180),
        valid=True, max_gap_s=65.0)
    assert integrator.counters["integrated_pcu_2_lv_charge_wh"]["value_wh"] == \
        pytest.approx(pcu2)


def test_pcu_dual_corrupt_restoration_journal_fails_closed(tmp_path):
    journal_path = tmp_path / "pcu-dual-restoration.json"
    journal_path.write_text('{"contract":"ari_sofar_pcu_dual_restoration_journal_v1",'
                            '"restoration_required":true,"sha256":"bad"}')
    journal_path.chmod(0o600)
    config = _dual_config(tmp_path)
    clock = FakeClock()
    transport = DualPcuTransport(clock)
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(owner, clock, 10.0)
        assert authority.calls == []
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["blocked_reason"] == \
            "restoration_journal_invalid"
        assert snapshot["pcu_dual"]["restoration"]["required"] is True
    finally:
        owner.close()


def test_pcu_dual_restoration_journal_recovery_after_restart(tmp_path):
    journal_path = tmp_path / "pcu-dual-restoration.json"
    original_identity = list(PCU_MODULES[1]["identity"])
    journal = PcuDualRestorationJournal(journal_path)
    journal.begin(transaction_id="synthetic-crash-txn",
                  original_identity_raw_words=original_identity)
    config = _dual_config(tmp_path)
    clock = FakeClock()
    transport = DualPcuTransport(clock)
    transport.selector = 2  # crash after target selector write, before restore
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(owner, clock, 12.0)
        assert transport.selector == 1
        assert authority.calls == [1]
        final_journal = journal.load()
        assert final_journal["restoration_required"] is False
        assert final_journal["restoration_verified"] is True
        assert final_journal["status"] == "completed"
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
    finally:
        owner.close()


def test_pcu_dual_selector_mismatch_and_read_failure_restore_bounded(tmp_path):
    # Failure after target selection: selector readback mismatch triggers
    # restore path and finishes with exactly target + restore writes.
    owner, transport, authority, clock = _dual_owner(tmp_path / "mismatch")
    transport.selector_mismatch_after_select_once = True
    try:
        snapshot = _advance(owner, clock, 45.0)
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert snapshot["pcu_dual"]["captures"]["pcu2_failures"] >= 1
    finally:
        owner.close()

    # Electrical-read communication failure after target selection still
    # restores PCU 1 and marks PCU 2 failed instead of using a partial sample.
    owner, transport, authority, clock = _dual_owner(tmp_path / "comm_fail")
    transport.fail_electrical_after_select_once = True
    try:
        snapshot = _advance(owner, clock, 45.0)
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert snapshot["pcu_dual"]["captures"]["pcu2_failures"] >= 1
        assert snapshot["pcu_dual"]["captures"]["pcu2_success"] == 0
    finally:
        owner.close()


def test_pcu_dual_transient_communication_failure_during_restore_retries_read_only(
        tmp_path):
    owner, transport, authority, clock = _dual_owner(tmp_path)
    try:
        for _ in range(40):
            clock.advance(1.0)
            snapshot = owner.run_cycle()
            if transport.selector == 2:
                break
        assert transport.selector == 2
        assert authority.calls == [2]
        transport.fail_pcu = True
        for _ in range(2):
            clock.advance(1.0)
            snapshot = owner.run_cycle()
        assert snapshot["pcu_dual"]["restoration"]["required"] is True
        assert authority.calls == [2]
        transport.fail_pcu = False
        _advance(owner, clock, 40.0)
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        assert owner._pcu_dual.snapshot()["restoration"]["required"] is False
        assert owner._pcu_dual.snapshot()["restoration"]["verified"] is True
    finally:
        owner.close()


def test_pcu_dual_module_disappearance_stops_writes_and_recovers(tmp_path):
    owner, transport, authority, clock = _dual_owner(tmp_path)
    try:
        deadline = clock.now + 120.0
        snapshot = None
        while clock.now < deadline:
            snapshot = _advance(owner, clock, 1.0)
            if owner._pcu_dual._phase == "idle" and transport.selector == 1 and \
                    len(authority.calls) >= 2:
                break
        writes_before = len(authority.calls)
        assert writes_before >= 2
        scheduler = owner._pcu_dual
        transport.force_population = 1
        scheduler._next_pcu1_due = clock.now + 1000.0
        scheduler._next_pcu2_due = clock.now
        snapshot = _advance(owner, clock, 20.0)
        assert len(authority.calls) == writes_before
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["captures"]["pcu2_failures"] >= 1
        assert "population_insufficient" in (
            snapshot["pcu_dual"]["modules"]["2"]["last_error"] or "")
        transport.force_population = None
        # Retry after bounded backoff resumes normal captures and restoration.
        _advance(owner, clock, 80.0)
        assert len(authority.calls) > writes_before
        assert authority.calls == [2, 1] * (len(authority.calls) // 2)
        assert transport.selector == 1
        assert owner._pcu_dual.snapshot()["restoration"]["required"] is False
    finally:
        owner.close()


def test_pcu_dual_restoration_failure_stays_durable_and_bounded(tmp_path):
    owner, transport, authority, clock = _dual_owner(tmp_path)
    authority.fail_serial_attempt_values.add(1)
    try:
        snapshot = _advance(owner, clock, 45.0)
        assert transport.selector == 2
        assert authority.calls == [2, 1]
        assert snapshot["pcu_dual"]["restoration"]["required"] is True
        assert snapshot["pcu_dual"]["restoration"]["verified"] is False
        assert snapshot["pcu_dual"]["restoration"]["blocked_reason"] == \
            "restoration_failed"
        journal = PcuDualRestorationJournal(
            tmp_path / "pcu-dual-restoration.json")
        record = journal.load()
        assert record["restoration_required"] is True
        assert record["status"] == "restoration_failed"
        assert record["restore_attempts"] == 1
    finally:
        owner.close()
    # A restart with the same journal and selector still at 2 must not exceed
    # the one-restore-attempt budget; it remains blocked with no new write.
    authority2 = FakeSelectorAuthority(transport)
    owner2 = LocalAcquisitionOwner(
        _dual_config(tmp_path), transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority2,
        ems_readiness_client=FakeEmsReadiness())
    owner2.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(owner2, clock, 10.0)
        assert transport.selector == 2
        assert authority2.calls == []
        assert snapshot["pcu_dual"]["restoration"]["required"] is True
        assert snapshot["pcu_dual"]["restoration"]["blocked_reason"] == \
            "restore_attempt_budget_exhausted"
    finally:
        owner2.close()


class StoreBackedSelectorAuthority:
    """Synthetic authority using the real CommandOwnershipStore validation."""

    def __init__(self, transport, store, identity):
        self.transport = transport
        self.store = store
        self.identity = identity
        self.gateway_available = True
        self.serial_writes: list[int] = []
        self.pre_transmission_rejections: list[str] = []
        self.owner_id = "pcu-dual:test"

    def write_selector(self, value: int, *, request_id: str | None = None):
        from ari_sofar.gateway.ownership import CommandOwnershipError
        error = RuntimeError("selector write rejected")
        error.serial_write_attempted = False
        if not self.gateway_available:
            error.category = "connection_lost"
            error.serial_write_attempted = False
            self.pre_transmission_rejections.append("gateway_unavailable")
            raise error
        try:
            self.store.acquire(
                **self.identity, mode="pcu_telemetry_control",
                owner_id=self.owner_id, ttl_s=30.0)
        except CommandOwnershipError as exc:
            error.category = exc.category
            error.serial_write_attempted = False
            self.pre_transmission_rejections.append(exc.category)
            raise error
        selector_lease = self.store.status(
            now=self.store.clock())["pcu_telemetry_active"][
                self.identity["channel"]]
        try:
            rejection = self.store.consume_pcu_telemetry_selector_write(
                channel=self.identity["channel"],
                lease_id=selector_lease["lease_id"],
                owner_id=selector_lease["owner_id"],
                mode="pcu_telemetry_control", max_writes=2)
            if rejection is not None:
                error.category = rejection[0]
                error.serial_write_attempted = False
                self.pre_transmission_rejections.append(rejection[0])
                raise error
            self.transport.selector = int(value)
            self.serial_writes.append(int(value))
            return {
                "request_status": "success",
                "outcome": "write_acknowledged_readback_verified",
                "write_acknowledged": True,
                "outcome_unknown": False,
                "serial_transmission": True,
                "physical_transmission": True,
                "readback_raw_words": [int(value)],
                "readback_match": True,
            }
        finally:
            try:
                self.store.release(
                    channel=self.identity["channel"],
                    lease_id=selector_lease["lease_id"],
                    owner_id=selector_lease["owner_id"],
                    mode="pcu_telemetry_control")
            except Exception:
                pass


def _ownership_store_authority_owner(tmp_path, scenario):
    from ari_sofar.gateway.ownership import CommandOwnershipStore
    clock = FakeClock()
    config = _dual_config(tmp_path)
    transport = DualPcuTransport(clock)
    identity = {
        "channel": "inverter_1", "slave_id": 1,
        "device_id": "inverter_home", "firmware": "V120005",
        "protocol_version": "01.36",
    }
    holder = {"store": CommandOwnershipStore(
        clock=clock.monotonic, wall_clock=clock.wall)}
    authority = StoreBackedSelectorAuthority(transport, holder["store"], identity)

    class MutableAuthority(StoreBackedSelectorAuthority):
        @property
        def store(self):
            return holder["store"]
        @store.setter
        def store(self, value):
            holder["store"] = value

    authority = MutableAuthority(transport, holder["store"], identity)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    return owner, transport, authority, clock, holder, identity


def _establish_autonomous(store, identity, owner_id="ems-autonomous:inverter_home:1",
                          ttl_s=30.0):
    return store.acquire(
        **identity, mode="autonomous_control", owner_id=owner_id, ttl_s=ttl_s)[0]


def _reach_pcu2_selected(owner, transport, clock):
    for _ in range(60):
        snapshot = _advance(owner, clock, 1.0)
        if transport.selector == 2:
            return snapshot
    raise AssertionError("scheduler did not select PCU 2")


def _resume_after_outage(owner, transport, clock, *, seconds=140.0):
    deadline = clock.now + seconds
    snapshot = None
    while clock.now < deadline:
        snapshot = _advance(owner, clock, 1.0)
        if transport.selector == 1 and owner._pcu_dual._phase == "idle" and \
                owner._pcu_dual.snapshot()["restoration"]["required"] is False:
            return snapshot
    raise AssertionError("scheduler did not restore selector after outage")


@pytest.mark.parametrize("scenario", [
    "autonomous_lease_expiration",
    "manual_takeover",
    "gateway_restart",
    "controller_failure",
])
def test_pcu_dual_restoration_recovers_after_ownership_or_controller_failure(
        tmp_path, scenario):
    owner, transport, authority, clock, holder, identity = \
        _ownership_store_authority_owner(tmp_path, scenario)
    store = holder["store"]
    autonomous = _establish_autonomous(store, identity)
    try:
        _reach_pcu2_selected(owner, transport, clock)
        journal = owner._pcu_dual.journal.load()
        assert journal["restoration_required"] is True
        assert journal["restore_attempts"] == 0
        assert transport.selector == 2
        assert authority.serial_writes == [2]

        if scenario == "autonomous_lease_expiration":
            # No controller renewal: primary autonomous lease expires by TTL.
            clock.advance(35.0)
            store.acquire = store.acquire
        elif scenario == "manual_takeover":
            store.release(
                channel="inverter_1", lease_id=autonomous["lease_id"],
                owner_id=autonomous["owner_id"], mode="autonomous_control")
            store.acquire(
                **identity, mode="manual_control", owner_id="operator:manual",
                ttl_s=600.0)
        elif scenario == "gateway_restart":
            # Gateway process restart clears transient leases; a new store has
            # no autonomous primary lease until controller reacquires.
            holder["store"] = type(store)(
                clock=clock.monotonic, wall_clock=clock.wall)
            authority.gateway_available = False
        else:  # controller_failure
            store.release(
                channel="inverter_1", lease_id=autonomous["lease_id"],
                owner_id=autonomous["owner_id"], mode="autonomous_control")

        # While ownership is unavailable, restoration attempts are refused
        # before serial transmission; no selector write occurs.
        for _ in range(25):
            snapshot = _advance(owner, clock, 1.0)
            if authority.pre_transmission_rejections:
                break
        assert authority.pre_transmission_rejections
        assert authority.serial_writes == [2]
        assert transport.selector == 2
        journal = owner._pcu_dual.journal.load()
        assert journal["restoration_required"] is True
        assert journal["restore_attempts"] == 0
        assert snapshot["pcu_dual"]["restoration"]["blocked_reason"] is None

        # Re-establish legitimate primary autonomous ownership (controller
        # recovery / manual release), then recovery restores selector 1.
        if scenario == "gateway_restart":
            authority.gateway_available = True
            # Gateway store has no leases; controller reacquires autonomous.
            _establish_autonomous(holder["store"], identity, owner_id="ems-new",
                                   ttl_s=600.0)
        elif scenario == "manual_takeover":
            manual = holder["store"].status()["active"]["inverter_1"]
            holder["store"].release(
                channel="inverter_1", lease_id=manual["lease_id"],
                owner_id=manual["owner_id"], mode="manual_control")
            _establish_autonomous(holder["store"], identity, owner_id="ems-new",
                                   ttl_s=600.0)
        elif scenario == "controller_failure":
            _establish_autonomous(holder["store"], identity, owner_id="ems-new",
                                   ttl_s=600.0)
        else:
            _establish_autonomous(holder["store"], identity, owner_id="ems-new",
                                   ttl_s=600.0)

        snapshot = _resume_after_outage(owner, transport, clock)
        assert transport.selector == 1
        assert authority.serial_writes == [2, 1]
        journal = owner._pcu_dual.journal.load()
        assert journal["restoration_required"] is False
        assert journal["restoration_verified"] is True
        assert journal["status"] == "completed"
        assert journal["restore_attempts"] == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
    finally:
        owner.close()


def test_gateway_pcu_telemetry_authority_is_narrow_and_requires_autonomous_lease(
        tmp_path):
    from contextlib import contextmanager
    import asyncio
    import http.client
    import threading
    from aiohttp.test_utils import TestServer
    from ari_sofar.gateway.ownership import CommandOwnershipStore
    from ari_sofar.gateway.protocol import (
        COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
        PROTOCOL_VERSION, READBACK_ENDPOINT, WRITE_ENDPOINT,
    )
    from ari_sofar.gateway.server import create_gateway_app
    from test_pcu_commissioning import (
        _acquire_lease, _http, _identity, _selector_gateway_config,
        _write_selector_body,
    )
    from test_unbalanced_support_physical import CommandSerial, CommandSerialFactory

    directory = tmp_path / "pcu_telemetry_authority"
    directory.mkdir()
    token = directory / "pcu_telemetry.token"
    token.write_text("pcu-telemetry-token")
    token.chmod(0o600)
    config_path, read_token, manual_token, commission_token, autonomous_token, \
        serial_path = _selector_gateway_config(
            directory, commission_token=True, autonomous_token=True)
    text = config_path.read_text()
    text = text.replace(
        f'commissioning_token_file = "{commission_token}"',
        f'commissioning_token_file = "{commission_token}"\n'
        f'pcu_telemetry_token_file = "{token}"')
    config_path.write_text(text)
    config = load_gateway_config(config_path)
    assert config.command.pcu_telemetry_token_file == str(token)
    assert config.command.rule_for_credential(
        0x6044, 1, "pcu_telemetry_control") is not None
    assert config.command.autonomous_rule_for(0x6044, 1) is None

    serial = CommandSerial(register_value=1, mode_value=3)
    serial.registers[0x6044] = 1
    factory = CommandSerialFactory(serial)
    store = CommandOwnershipStore()
    app = create_gateway_app(
        config, token="read-token", command_token="write-token",
        autonomous_command_token="autonomous-token",
        commissioning_command_token="commission-token",
        pcu_telemetry_command_token="pcu-telemetry-token",
        serial_factories={"inverter_1": factory}, ownership_store=store)
    loop = asyncio.new_event_loop()
    ready = {}

    def run():
        asyncio.set_event_loop(loop)
        async def start():
            server = TestServer(app)
            await server.start_server()
            ready["port"] = server.port
            ready["server"] = server
        loop.run_until_complete(start())
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    for _ in range(100):
        if "port" in ready:
            break
        time.sleep(0.02)
    try:
        port = ready["port"]
        # Dedicated token cannot acquire manual/autonomous/commissioning mode.
        for mode in ("manual_control", "autonomous_control", "commissioning_control"):
            status, body = _acquire_lease(
                port, mode=mode, owner_id="bad", token="pcu-telemetry-token")
            assert body.get("error_category") == "command_credential_scope_mismatch"
        # Cannot acquire selector authority while no autonomous lease is active.
        status, body = _acquire_lease(
            port, mode="pcu_telemetry_control",
            owner_id="pcu-dual:test", token="pcu-telemetry-token")
        assert status != 200
        assert body["error_category"] == "pcu_telemetry_requires_autonomous_control"
        # Other credentials cannot acquire the selector authority scope.
        for tok in ("write-token", "autonomous-token", "commission-token"):
            status, body = _acquire_lease(
                port, mode="pcu_telemetry_control",
                owner_id="bad", token=tok)
            assert body.get("error_category") == "command_credential_scope_mismatch"
        # Establish the normal autonomous EMS lease without any handover.
        status, acquired = _acquire_lease(
            port, mode="autonomous_control",
            owner_id="ems-autonomous:inverter_home:1", token="autonomous-token")
        assert status == 200, acquired
        # Dedicated selector authority can now acquire independently and make
        # at most two exact selector writes per lease; no EMS handover occurs.
        status, lease = _acquire_lease(
            port, mode="pcu_telemetry_control",
            owner_id="pcu-dual:test", token="pcu-telemetry-token")
        assert status == 200, lease
        selector_lease = lease["ownership"]
        ownership = {
            "lease_id": selector_lease["lease_id"],
            "owner_id": selector_lease["owner_id"],
            "mode": selector_lease["mode"],
        }
        for index, value in enumerate((2, 1)):
            status, body = _http(
                port, "POST", WRITE_ENDPOINT, token="pcu-telemetry-token",
                body=_write_selector_body(
                    f"auto-write-{index}", f"auto-nonce-{index}", value,
                    ownership))
            assert status == 200 and body.get("request_status") == "success", body
            assert body["words"] == [value]
            assert body["physical_transmission"] is True
        # Third write is refused before serial dispatch.
        status, body = _http(
            port, "POST", WRITE_ENDPOINT, token="pcu-telemetry-token",
            body=_write_selector_body("auto-write-3", "auto-nonce-3", 2, ownership))
        assert status == 403 and body["error_category"] == \
            "pcu_telemetry_write_limit_exceeded"
        # Dedicated selector credential cannot use another command rule.
        status, body = _http(
            port, "POST", WRITE_ENDPOINT, token="pcu-telemetry-token",
            body=_write_selector_body("auto-write-other", "auto-nonce-other", 2,
                                      ownership) | {
                "register_address": 0x1110, "words": [0]})
        assert status == 403 and body["error_category"] == "register_not_allowed"
        # Releasing autonomous ownership invalidates the selector lease.
        status, body = _http(
            port, "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
            token="autonomous-token",
            body={**_identity(), "request_id": "release-auto",
                  "lease_id": acquired["ownership"]["lease_id"],
                  "owner_id": acquired["ownership"]["owner_id"],
                  "mode": "autonomous_control"})
        assert status == 200, body
        status, body = _http(
            port, "POST", WRITE_ENDPOINT, token="pcu-telemetry-token",
            body=_write_selector_body("auto-write-4", "auto-nonce-4", 2, ownership))
        assert status in (403, 409)
        assert body["error_category"] == \
            "pcu_telemetry_requires_autonomous_control"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(ready["server"].close())
        loop.close()


def test_gateway_pcu_telemetry_authority_store_rules():
    from ari_sofar.gateway.ownership import (
        CommandOwnershipError, CommandOwnershipStore,
    )
    store = CommandOwnershipStore(clock=lambda: 10.0)
    # Requires active autonomous primary lease.
    with pytest.raises(CommandOwnershipError) as excinfo:
        store.acquire(
            channel="inverter_1", slave_id=1, device_id="inverter_home",
            firmware="V120005", protocol_version="01.36",
            mode="pcu_telemetry_control", owner_id="pcu-dual:test",
            ttl_s=30.0)
    assert excinfo.value.category == "pcu_telemetry_requires_autonomous_control"
    autonomous, _ = store.acquire(
        channel="inverter_1", slave_id=1, device_id="inverter_home",
        firmware="V120005", protocol_version="01.36",
        mode="autonomous_control", owner_id="ems-autonomous:inverter_home:1",
        ttl_s=30.0)
    selector, renewed = store.acquire(
        channel="inverter_1", slave_id=1, device_id="inverter_home",
        firmware="V120005", protocol_version="01.36",
        mode="pcu_telemetry_control", owner_id="pcu-dual:test",
        ttl_s=30.0)
    assert renewed is False and selector["mode"] == "pcu_telemetry_control"
    ownership = {
        "lease_id": selector["lease_id"],
        "owner_id": selector["owner_id"],
        "mode": selector["mode"],
    }
    assert store.validate(
        ownership=ownership, channel="inverter_1", slave_id=1,
        device_id="inverter_home", firmware="V120005",
        protocol_version="01.36") is None
    assert store.consume_pcu_telemetry_selector_write(
        channel="inverter_1", lease_id=selector["lease_id"],
        owner_id=selector["owner_id"], mode="pcu_telemetry_control",
        max_writes=2) is None
    assert store.consume_pcu_telemetry_selector_write(
        channel="inverter_1", lease_id=selector["lease_id"],
        owner_id=selector["owner_id"], mode="pcu_telemetry_control",
        max_writes=2) is None
    rejected = store.consume_pcu_telemetry_selector_write(
        channel="inverter_1", lease_id=selector["lease_id"],
        owner_id=selector["owner_id"], mode="pcu_telemetry_control",
        max_writes=2)
    assert rejected[0] == "pcu_telemetry_write_limit_exceeded"
    # Releasing autonomous ownership invalidates selector authority validation.
    store.release(
        channel="inverter_1", lease_id=autonomous["lease_id"],
        owner_id=autonomous["owner_id"], mode="autonomous_control")
    assert store.validate(
        ownership=ownership, channel="inverter_1", slave_id=1,
        device_id="inverter_home", firmware="V120005",
        protocol_version="01.36")[0] == "pcu_telemetry_requires_autonomous_control"
    store.release(
        channel="inverter_1", lease_id=selector["lease_id"],
        owner_id=selector["owner_id"], mode="pcu_telemetry_control")


# -- production timing reproduction with observed Stage 1 latencies ----------
OBSERVED_LATENCY_MS = {
    "ac": 169.0611, "pv": 62.4262, "battery": 79.3114,
    "load_mask": 63.5512, "load_total": 64.0785,
    "load_l1": 60.6564, "load_l2": 47.8709, "load_l3": 63.3435,
    "state": 63.6023, "dc_bus_voltage": 63.6577,
    "energy_storage_mode": 65.1245, "passive_timeout_action": 60.8379,
    "passive_schedule": 63.4037, "fault_words_1_18": 95.6994,
    "fault_words_19_30": 79.3343, "bms_realtime": 81.5332,
    "bms_alarms": 64.2919, "bms_version": 63.5442,
    "battery_current_limits": 63.5414,
    "realtime_sysinfo_mask": 62.6694, "battery_totals_mask": 61.6056,
    "bms_system_mask": 62.5457, "remote_control_mask": 62.5650,
    "remote3_mask": 63.8524,
    "pcu_selector": 62.4472, "pcu_state_temperature": 63.8173,
    "pcu_electrical": 63.3471,
}


def _observed_range_latencies():
    from ari_sofar.local_acquisition.plan import ALL_SPECS
    result = {(spec.address, spec.count):
              OBSERVED_LATENCY_MS.get(spec.name, 63.0) / 1000.0
              for spec in ALL_SPECS}
    result.update({
        (0x6004, 1): 61.0393 / 1000.0,
        (0x6010, 11): 66.3440 / 1000.0,
        (0x6020, 3): OBSERVED_LATENCY_MS["pcu_state_temperature"] / 1000.0,
        (0x602C, 4): OBSERVED_LATENCY_MS["pcu_electrical"] / 1000.0,
        (0x6044, 1): OBSERVED_LATENCY_MS["pcu_selector"] / 1000.0,
    })
    return result


RANGE_LATENCY_S = _observed_range_latencies()


class ObservedLatencyTransport(DualPcuTransport):
    def read_holding_registers(self, address, quantity):
        self.clock.advance(RANGE_LATENCY_S.get((address, quantity), 0.063))
        return super().read_holding_registers(address, quantity)


class ObservedLatencyAuthority(FakeSelectorAuthority):
    def write_selector(self, value: int, *, request_id: str | None = None):
        self.transport.clock.advance(0.131305)  # Stage 2 observed FC16 latency
        return super().write_selector(value, request_id=request_id)


def test_production_config_matches_reviewed_schedule_defaults():
    example = load_local_acquisition_config("config.local-acquisition.example.toml")
    assert example.poll_interval_s == 1.0
    assert example.cycle_budget_s == 0.90
    assert example.max_control_blocks_per_cycle == 3
    assert example.state_interval_s == 3.0
    assert example.dc_bus_interval_s == 3.0
    assert example.mode_interval_s == 5.0
    assert example.battery_limits_interval_s == 5.0
    assert example.passive_fault_bms_interval_s == 5.0
    assert example.pcu_interval_s == 30.0
    assert example.mask_refresh_s == 300.0
    assert example.pcu_dual.enabled is False
    assert example.pcu_dual.energy_max_gap_s == 90.0
    assert example.pcu_dual.max_actions_per_cycle == 3
    assert example.pcu_dual.trial_duration_s == 0.0
    assert example.pcu_dual.max_selector_transactions == 0
    assert example.pcu_dual.max_selector_writes == 0


def test_pcu_dual_production_schedule_with_observed_latencies_keeps_priority(
        tmp_path):
    """Production 1 s/0.90 s/max-3 schedule, actual observed serial latencies."""
    from ari_sofar.local_acquisition.plan import ESSENTIAL_SPECS
    clock = FakeClock()
    config = _dual_config(
        tmp_path, max_control_blocks_per_cycle=3,
        poll_interval_s=1.0, cycle_budget_s=0.90,
        on_demand_margin_s=0.05, state_interval_s=3.0,
        dc_bus_interval_s=3.0, mode_interval_s=5.0,
        battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0, pcu_interval_s=30.0,
        mask_refresh_s=300.0, snapshot_max_age_s=3.0,
        ownership_ttl_s=30.0,
        pcu1_interval_s=30.0, pcu2_interval_s=60.0,
        energy_max_gap_s=90.0)
    transport = ObservedLatencyTransport(clock)
    authority = ObservedLatencyAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    essential_names = tuple(spec.name for spec in ESSENTIAL_SPECS)
    protection_names = (
        "fault_words_1_18", "fault_words_19_30", "bms_alarms",
        "battery_current_limits", "energy_storage_mode",
        "passive_schedule", "passive_timeout_action")
    try:
        next_deadline = clock.now
        max_controls = 0
        max_duration = 0.0
        essential_failures = 0
        protection_failures_after_warmup = 0
        protection_failures_during_selector2 = 0
        warmup_missing_protection = 0
        first_fresh = None
        last_selector = transport.selector
        selector_changes = 0
        cycles = 0
        selector2_cycles = 0
        selector_dwells: list[float] = []
        dwell_started: float | None = None
        snapshot = None
        capture_marks = {"1": [], "2": []}
        previous_capture_counts = {"1": 0, "2": 0}
        # Finish any in-flight bounded selector transaction after the 10-minute
        # window so final-state assertions evaluate a complete restoration.
        while (clock.now < 600.0 or transport.selector != 1 or
               owner._pcu_dual._phase != "idle") and clock.now < 680.0:
            if clock.now < next_deadline:
                clock.advance(next_deadline - clock.now)
            started = clock.now
            snapshot = owner.run_cycle()
            cycles += 1
            elapsed = clock.now - started
            next_deadline = started + config.poll_interval_s
            if elapsed > config.poll_interval_s:
                next_deadline = clock.now + config.poll_interval_s
            max_duration = max(max_duration, elapsed)
            scheduling = snapshot.get("scheduling") or {}
            max_controls = max(
                max_controls,
                int(scheduling.get("last_control_blocks") or 0))
            blocks = snapshot.get("blocks") or {}
            if not all(isinstance(blocks.get(name), dict) and
                       blocks[name].get("fresh") is True and
                       blocks[name].get("outcome") == "success"
                       for name in essential_names):
                essential_failures += 1
            missing_protection = [
                name for name in protection_names
                if not (isinstance(blocks.get(name), dict) and
                        blocks[name].get("fresh") is True and
                        blocks[name].get("outcome") == "success")]
            if missing_protection:
                if first_fresh is None:
                    warmup_missing_protection += 1
                else:
                    protection_failures_after_warmup += 1
            elif first_fresh is None:
                first_fresh = clock.now
            if transport.selector != last_selector:
                selector_changes += 1
                if transport.selector == 2:
                    dwell_started = clock.now
                elif dwell_started is not None:
                    selector_dwells.append(clock.now - dwell_started)
                    dwell_started = None
            if transport.selector == 2:
                selector2_cycles += 1
                if missing_protection:
                    protection_failures_during_selector2 += 1
            last_selector = transport.selector
            for module in ("1", "2"):
                count = int(snapshot["pcu_dual"]["captures"][
                    f"pcu{module}_success"])
                if count > previous_capture_counts[module]:
                    previous_capture_counts[module] = count
                    capture_marks[module].append(clock.now)
        if dwell_started is not None:
            selector_dwells.append(clock.now - dwell_started)
        assert cycles >= 600
        assert max_controls <= config.max_control_blocks_per_cycle == 3
        assert essential_failures == 0
        assert warmup_missing_protection <= 5
        assert protection_failures_after_warmup == 0
        assert protection_failures_during_selector2 == 0
        assert selector_changes >= 10 and selector2_cycles > 0
        # Multi-action slack advance reduced observed selector-2 dwell from
        # ~14 s to <= 8 s without removing any precheck/restore step.
        assert selector_dwells and max(selector_dwells) <= 8.0
        assert authority.calls == [2, 1] * (len(authority.calls) // 2)
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["captures"]["pcu2_success"] >= 5
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert json.loads(json.dumps(snapshot))["pcu_dual"] == \
            snapshot["pcu_dual"]
        for module in ("1", "2"):
            marks = capture_marks[module]
            gaps = [b - a for a, b in zip(marks, marks[1:])]
            assert gaps and max(gaps) < config.pcu_dual.energy_max_gap_s
        assert owner.runtime.energy.counters[
            "integrated_pcu_2_lv_charge_wh"]["value_wh"] > 0
        # Owner holds the snapshot lock across the cycle; observed-latency maximum
        # is the snapshot API blocking upper bound and stays below poll/API limits.
        assert max_duration < 1.0
        assert max_duration < 4.0
    finally:
        owner.close()


def test_pcu_dual_bounded_trial_enforces_local_limits_and_does_not_repeat(tmp_path):
    owner, transport, authority, clock = _dual_owner(
        tmp_path, pcu1_interval_s=10.0, pcu2_interval_s=10.0,
        trial_duration_s=900.0, max_selector_transactions=2,
        max_selector_writes=4)
    try:
        snapshot = _advance(owner, clock, 60.0)
        # Two bounded selector transactions, each with exact target/restore.
        assert authority.calls == [2, 1, 2, 1]
        assert transport.selector == 1
        trial = snapshot["pcu_dual"]["trial"]
        assert trial["bounded"] is True
        assert trial["status"] == "completed"
        assert trial["stopped_reason"] == "max_selector_transactions_reached"
        assert trial["transactions_started"] == 2
        assert trial["transactions_completed"] == 2
        assert trial["physical_selector_writes"] == 4
        assert trial["restoration_reserved"] is False
        state_path = Path(owner.config.pcu_dual.trial_state_file)
        assert state_path.is_file()
        assert state_path.stat().st_mode & 0o077 == 0
        written = authority.calls[:]
        # No automatic extension or further switching while running.
        _advance(owner, clock, 120.0)
        assert authority.calls == written
        assert transport.selector == 1
        # Restart with the same completed ledger cannot repeat the trial.
        restarted_authority = FakeSelectorAuthority(transport)
        restarted = LocalAcquisitionOwner(
            owner.config, transport=transport, clock=clock.monotonic,
            wall_clock=clock.wall, pcu_selector_authority=restarted_authority,
            ems_readiness_client=FakeEmsReadiness())
        try:
            restarted_snapshot = _advance(restarted, clock, 120.0)
            assert restarted_authority.calls == []
            assert restarted_snapshot["pcu_dual"]["trial"]["status"] == "completed"
            assert restarted_snapshot["pcu_dual"]["trial"]["stopped_reason"] == \
                "max_selector_transactions_reached"
        finally:
            restarted.close()
    finally:
        owner.close()
    # Local config validation requires restoration-write reservation capacity.
    with pytest.raises(ValueError, match="reserve 2 writes"):
        _dual_config(tmp_path / "bad", trial_duration_s=900.0,
                     max_selector_transactions=2, max_selector_writes=3)


def test_pcu_dual_bounded_trial_expires_locally_and_preserves_restoration(tmp_path):
    owner, transport, authority, clock = _dual_owner(
        tmp_path, pcu1_interval_s=5.0, pcu2_interval_s=5.0,
        trial_duration_s=7.0, max_selector_transactions=15,
        max_selector_writes=30)
    try:
        # Run to expiry; any transaction already past target write must still
        # restore selector 1 even after the trial deadline.
        deadline = clock.now + 30.0
        snapshot = None
        while clock.now < deadline:
            snapshot = _advance(owner, clock, 1.0)
            if snapshot["pcu_dual"]["trial"]["status"] == "expired" and \
                    owner._pcu_dual._phase == "idle":
                break
        assert snapshot is not None
        assert snapshot["pcu_dual"]["trial"]["status"] == "expired"
        assert snapshot["pcu_dual"]["trial"]["stopped_reason"] == "trial_expired"
        assert transport.selector == 1
        assert authority.calls == [2, 1] * (len(authority.calls) // 2)
        written = len(authority.calls)
        assert written <= 30
        _advance(owner, clock, 60.0)
        assert len(authority.calls) == written
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
    finally:
        owner.close()


def test_pcu_dual_pre_transmission_refusal_is_definite_not_transmitted():
    from ari_sofar.local_acquisition.pcu_dual import _write_payload
    from datetime import datetime, timezone

    class Refusal(RuntimeError):
        selector_pre_transmission_refusal = True

    now = datetime.now(timezone.utc)
    payload = _write_payload(
        None, Refusal("journal prepare failed"), now, now, 0.0)
    assert payload["success"] is False
    assert payload["definitely_not_transmitted"] is True
    assert payload["outcome_unknown"] is False
    assert payload["serial_write_attempted"] is False
