from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

import pytest

import ari_sofar.acquisition as acquisition
from ari_sofar.acquisition import (acquire_cycle, next_electrical_deadline,
                                   run_worker)
from ari_sofar.catalogue import load_catalogue
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.devices import get_device, load_settings
from ari_sofar.metadata_discovery import MetadataDiscovery
from ari_sofar.scheduling import StateScheduler
from ari_sofar.storage import Store
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]


class Clock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeTransport:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address == self.fail_at:
            raise TimeoutError("fixture timeout")
        return [2] if address == 0x0404 else [0] * count

    def disconnect(self):
        pass


def device(**overrides):
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    return replace(base, **overrides)


def catalogues():
    return (load_catalogue(ROOT / "registers/sofar_hyd_g3.toml"),
            load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml"))


def cycle(device_value, catalogue, transport, store, scheduler, *, deadline=None):
    return acquire_cycle(
        device_value, transport, catalogue, store,
        state_scheduler=scheduler,
        next_deadline=deadline if deadline is not None else scheduler.clock())


def test_catalogue_policy_preserves_base_and_v03_behavior():
    base, extended = catalogues()
    clock = Clock()
    disabled = StateScheduler(device(), base, clock=clock)
    assert disabled.enabled is False
    enabled = StateScheduler(device(), extended, clock=clock)
    assert enabled.enabled is True
    assert enabled.decide(clock(), clock() + 1)["request"] is True


def test_disabled_and_every_cycle_policies_do_not_fabricate_state(tmp_path):
    base, _ = catalogues()
    clock = Clock()
    store = Store(tmp_path / "disabled.sqlite")
    transport = FakeTransport()
    scheduler = StateScheduler(device(state_policy="disabled"), base, clock=clock)
    cycle(device(state_policy="disabled"), base, transport, store, scheduler,
          deadline=clock() + 1)
    assert transport.calls == [(0x0480, 62), (0x0584, 6), (0x0604, 6)]
    assert store.db.execute(
        "select count(*) from blocks where name='state'").fetchone()[0] == 0
    store.close()

    store = Store(tmp_path / "every.sqlite")
    transport = FakeTransport()
    scheduler = StateScheduler(device(state_policy="every_cycle"), base,
                               clock=clock)
    cycle(device(state_policy="every_cycle"), base, transport, store, scheduler,
          deadline=clock() + 1)
    assert transport.calls[-1] == (0x0404, 1)
    assert store.db.execute(
        "select count(*) from measurements where name='inverter_operating_state'"
    ).fetchone()[0] == 1
    assert scheduler.last_result["status"] == "acquired"
    store.close()


def test_fixed_interval_policy_uses_monotonic_clock(tmp_path):
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="fixed_interval", state_interval_s=2.0)
    scheduler = StateScheduler(configured, base, clock=clock)
    store = Store(tmp_path / "fixed.sqlite")
    transport = FakeTransport()
    cycle(configured, base, transport, store, scheduler, deadline=clock() + 1)
    assert transport.calls[-1] == (0x0404, 1)
    clock.advance(1.0)
    cycle(configured, base, transport, store, scheduler, deadline=clock() + 1)
    assert transport.calls[-1] == (0x0604, 6)
    assert scheduler.last_decision["status"] == "not_due"
    clock.advance(1.0)
    cycle(configured, base, transport, store, scheduler, deadline=clock() + 1)
    assert transport.calls[-1] == (0x0404, 1)
    store.close()


def test_adaptive_requests_with_sufficient_margin_and_defers_when_short(tmp_path):
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="adaptive")
    scheduler = StateScheduler(configured, base, clock=clock)
    scheduler.latencies.append((clock(), 0.2))
    store = Store(tmp_path / "adaptive.sqlite")
    transport = FakeTransport()
    cycle(configured, base, transport, store, scheduler, deadline=clock() + 1.0)
    assert transport.calls[-1] == (0x0404, 1)
    assert scheduler.last_result["status"] == "acquired"

    # A slow electrical sequence leaves too little margin: no state request.
    transport.calls.clear()
    cycle(configured, base, transport, store, scheduler, deadline=clock() + 0.1)
    assert (0x0404, 1) not in transport.calls
    assert scheduler.last_decision["status"] == "deferred_for_electrical_priority"
    assert store.db.execute(
        "select count(*) from blocks where name='state'").fetchone()[0] == 1
    store.close()


def test_failure_penalty_separates_link_and_local_failures():
    base, _ = catalogues()
    clock = Clock()
    scheduler = StateScheduler(device(state_policy="adaptive"), base, clock=clock)
    scheduler.record_result("communication_failed", 100.0)
    assert scheduler.decide(clock(), clock() + 0.6)["failure_penalty_s"] > 0
    scheduler.record_result("storage_failed", 100.0)
    assert scheduler.decide(clock(), clock() + 0.6)["failure_penalty_s"] > 0
    scheduler.record_result("decode_failed", 100.0)
    decision = scheduler.decide(clock(), clock() + 0.6)
    assert decision["failure_penalty_s"] == 0
    assert decision["last_failure_status"] == "decode_failed"


def test_deadline_authority_cases_stay_conservative():
    base, _ = catalogues()
    clock = Clock(200.0)
    scheduler = StateScheduler(device(state_policy="adaptive"), base, clock=clock)
    scheduler.latencies.append((clock(), 0.1))
    # Normal: one interval.
    assert next_electrical_deadline(100.0, 1.0) == 101.0
    # Late start / slow connection / backoff: the stored target may be past.
    # A past next_deadline yields no state request, never a forced one.
    assert next_electrical_deadline(101.0, 1.0) == 102.0
    assert scheduler.decide(clock(), 102.0)["request"] is False
    assert scheduler.decide(clock(), 200.5)["request"] is True
    # Metadata reserve can only reduce state eligibility.
    assert scheduler.decide(clock(), 200.5, metadata_reserve=0.5)["request"] is False


def test_failure_penalty_expires_without_any_successful_state_acquisition():
    base, _ = catalogues()
    clock = Clock()
    scheduler = StateScheduler(device(state_policy="adaptive"), base, clock=clock)
    scheduler.record_result("communication_failed", 100.0)
    assert scheduler.decide(clock(), clock() + 0.6)["request"] is False
    clock.advance(31.0)
    decision = scheduler.decide(clock(), clock() + 0.6)
    assert decision["failure_penalty_expired"] is True
    assert decision["failure_penalty_s"] == 0
    assert decision["request"] is True
    assert scheduler.last_success_at is None


def test_repeated_deferrals_keep_the_conservative_latency_requirement():
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="adaptive", state_max_deferrals=2)
    scheduler = StateScheduler(configured, base, clock=clock)
    scheduler.latencies.append((clock(), 0.5))
    decisions = [scheduler.decide(clock(), clock() + 0.6) for _ in range(3)]
    assert [item["status"] for item in decisions] == [
        "deferred_for_electrical_priority"] * 3
    assert [item["request"] for item in decisions] == [False, False, False]
    assert decisions[-1]["deferral_threshold_reached"] is True
    assert scheduler.consecutive_deferrals == 3
    # Near the electrical deadline the conservative estimate still prevents a
    # request even after the diagnostic threshold was reached.
    assert scheduler.decide(clock(), clock() + 0.1)["request"] is False
    # A generous margin does allow acquisition without reducing the estimate.
    assert scheduler.decide(clock(), clock() + 2.0)["request"] is True


def test_latency_history_window_startup_failure_and_outlier_recovery():
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="adaptive")
    scheduler = StateScheduler(configured, base, clock=clock)
    # Startup: conservative fallback, no permanent suppression.
    assert scheduler.decide(clock(), clock() + 0.7)["request"] is True
    # A very slow recent sample suppresses the request while it is in window.
    scheduler.latencies.append((clock(), 5.0))
    assert scheduler.decide(clock(), clock() + 0.7)["request"] is False
    # Older than the bounded window: the outlier expires.
    clock.advance(121.0)
    assert scheduler.decide(clock(), clock() + 0.7)["request"] is True
    # An isolated failure adds a bounded penalty; it expires even without a
    # successful state acquisition, so it cannot cause permanent lockout.
    scheduler.record_result("communication_failed", 100.0)
    assert scheduler.decide(clock(), clock() + 0.6)["request"] is False
    clock.advance(31.0)
    expired = scheduler.decide(clock(), clock() + 0.6)
    assert expired["failure_penalty_expired"] is True
    assert expired["request"] is True
    scheduler.record_result("acquired", 100.0)
    assert scheduler.recent_failure is False
    assert scheduler.last_success_at == clock()


def test_excessive_deferral_age_is_reported_not_promoted():
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="adaptive", state_max_deferrals=1)
    scheduler = StateScheduler(configured, base, clock=clock)
    scheduler.last_success_at = clock() - 400.0
    decision = scheduler.decide(clock(), clock() + 0.01)
    assert decision["state_age_s"] == 400.0
    assert decision["deferral_threshold_reached"] is True
    assert decision["request"] is False
    assert decision["status"] == "deferred_for_electrical_priority"


def test_state_failure_preserves_electrical_and_records_failure(tmp_path):
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="every_cycle")
    scheduler = StateScheduler(configured, base, clock=clock)
    store = Store(tmp_path / "failure.sqlite")
    transport = FakeTransport(fail_at=0x0404)
    cycle(configured, base, transport, store, scheduler, deadline=clock() + 1)
    assert [call[0] for call in transport.calls] == [
        0x0480, 0x0584, 0x0604, 0x0404]
    assert store.db.execute(
        "select outcome from blocks where name='state'").fetchone()[0] == (
            "communication_error")
    assert scheduler.last_result["status"] == "communication_failed"
    assert store.db.execute(
        "select count(*) from measurements where name='inverter_operating_state'"
    ).fetchone()[0] == 0
    store.close()


def test_state_decode_and_storage_failures_are_distinct(tmp_path, monkeypatch):
    base, _ = catalogues()
    clock = Clock()
    configured = device(state_policy="every_cycle")
    original_decode = acquisition.decode_block

    def decode(catalogue, address, words):
        if address == 0x0404:
            raise ValueError("fixture decode failure")
        return original_decode(catalogue, address, words)

    monkeypatch.setattr(acquisition, "decode_block", decode)
    store = Store(tmp_path / "decode.sqlite")
    scheduler = StateScheduler(configured, base, clock=clock)
    cycle(configured, base, FakeTransport(), store, scheduler, deadline=clock() + 1)
    assert scheduler.last_result["status"] == "decode_failed"
    store.close()
    monkeypatch.setattr(acquisition, "decode_block", original_decode)

    original_add = Store.add_measurements

    def add(self, cycle_id, device_id, catalogue_id, catalogue_version,
            block_id, communication, decoded, signs):
        if communication.name == "state":
            raise RuntimeError("fixture storage failure")
        return original_add(self, cycle_id, device_id, catalogue_id,
                            catalogue_version, block_id, communication,
                            decoded, signs)

    monkeypatch.setattr(Store, "add_measurements", add)
    store = Store(tmp_path / "storage.sqlite")
    scheduler = StateScheduler(configured, base, clock=clock)
    cycle(configured, base, FakeTransport(), store, scheduler, deadline=clock() + 1)
    assert scheduler.last_result["status"] == "storage_failed"
    assert store.db.execute(
        "select count(*) from measurements where name='inverter_operating_state'"
    ).fetchone()[0] == 0
    store.close()


def test_independent_device_schedulers_and_metadata_reserve():
    base, _ = catalogues()
    clock = Clock()
    first = StateScheduler(device(state_policy="adaptive"), base, clock=clock)
    second = StateScheduler(device(state_policy="every_cycle"), base, clock=clock)
    first.latencies.append((clock(), 0.2))
    assert first.decide(clock(), clock() + 0.1)["status"] == (
        "deferred_for_electrical_priority")
    assert second.decide(clock(), clock() + 0.1)["status"] == "due"
    # A metadata reservation consumes scheduler margin only for adaptive mode.
    first2 = StateScheduler(device(state_policy="adaptive"), base, clock=clock)
    first2.latencies.append((clock(), 0.2))
    no_reserve = first2.decide(clock(), clock() + 0.6)
    assert no_reserve["request"] is True
    first3 = StateScheduler(device(state_policy="adaptive"), base, clock=clock)
    first3.latencies.append((clock(), 0.2))
    with_reserve = first3.decide(clock(), clock() + 0.6, metadata_reserve=0.5)
    assert with_reserve["request"] is False
    assert with_reserve["metadata_reserve_applied_s"] == 0.5
    # At the diagnostic threshold the metadata reserve is waived, but the
    # conservative latency estimate is not.
    first3.consecutive_deferrals = first3.max_deferrals
    waived = first3.decide(clock(), clock() + 0.6, metadata_reserve=0.5)
    assert waived["deferral_threshold_reached"] is True
    assert waived["metadata_reserve_applied_s"] == 0.0


def test_next_electrical_deadline_is_the_shared_earliest_target():
    assert next_electrical_deadline(100.0, 1.0) == 101.0
    assert next_electrical_deadline(101.0, 1.0) == 102.0
    # After a long backoff the stored deadline is stale (past). The worker
    # rebases to completion+poll, which is later; optional scheduling uses the
    # earlier target, so it never overestimates its margin.
    assert next_electrical_deadline(101.0, 1.0) == 102.0


def test_metadata_reserve_is_only_present_while_due():
    catalogue = load_auxiliary(
        ROOT / "registers/sofar_g3_aux_122_candidate4.toml")
    discovery = MetadataDiscovery(catalogue, 3600)
    discovery.next_due = 0.0
    assert discovery.is_due()
    assert discovery.reserve_seconds() > 0
    discovery.next_due = time.monotonic() + 100
    assert not discovery.is_due()
    assert discovery.reserve_seconds() == 0


def test_adaptive_state_acquisition_works_with_base_catalogue(tmp_path):
    base, _ = catalogues()
    configured = device(state_policy="adaptive")
    store = Store(tmp_path / "base-adaptive.sqlite")
    transport = FakeTransport()
    run_worker(configured, lambda _: transport, base, store, cycles=2)
    assert transport.calls.count((0x0404, 1)) >= 1
    assert store.db.execute(
        "select count(*) from blocks where name='ac' and register_count=62"
    ).fetchone()[0] == 2
    row = store.db.execute("""
        select value,catalogue_id,catalogue_version,decoder_version,raw_words_json
        from measurements where name='inverter_operating_state' limit 1
    """).fetchone()
    assert row is not None
    assert row[0] == 2
    assert row[1] == "sofar_hyd_g3" and row[2] == "0.2.0"
    assert row[3]
    assert row[4] == "[2]"
    assert len(base.definitions) == 52
    store.close()


def test_base_catalogue_state_is_visible_to_existing_transition_consumer(tmp_path):
    base, _ = catalogues()
    class StateTransport(FakeTransport):
        state = 0
        def read_holding_registers(self, address, count):
            if address == 0x0404:
                self.calls.append((address, count))
                return [self.state]
            return super().read_holding_registers(address, count)

    transport = StateTransport()
    configured = device(state_policy="every_cycle")
    store = Store(tmp_path / "base-transition.sqlite")
    run_worker(configured, lambda _: transport, base, store, cycles=1)
    transport.state = 2
    run_worker(configured, lambda _: transport, base, store, cycles=1)
    store.close()
    now = datetime.now(timezone.utc)
    result = EvidenceQueries(tmp_path / "base-transition.sqlite").operating_transitions(
        configured.id, (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=1)).isoformat())
    assert len(result["transitions"]) == 1
    state = result["transitions"][0]["first_observed_state"]
    assert state["catalogue_id"] == "sofar_hyd_g3"
    assert state["catalogue_version"] == "0.2.0"


def test_base_adaptive_preserves_existing_electrical_series(tmp_path):
    base, _ = catalogues()
    def ac_rows(path):
        store = Store(path)
        try:
            return store.db.execute("""
                SELECT m.name,m.value,m.raw_words_json,m.catalogue_id,
                       m.catalogue_version,m.decoder_version
                FROM measurements m JOIN blocks b ON b.block_id=m.block_id
                WHERE b.name='ac' ORDER BY m.cycle_id,m.name
            """).fetchall()
        finally:
            store.close()

    first_store = Store(tmp_path / "base-disabled-2.sqlite")
    second_store = Store(tmp_path / "base-adaptive-2.sqlite")
    run_worker(device(state_policy="disabled"), lambda _: FakeTransport(),
               base, first_store, cycles=2)
    run_worker(device(state_policy="adaptive"), lambda _: FakeTransport(),
               base, second_store, cycles=2)
    first_store.close(); second_store.close()
    assert ac_rows(tmp_path / "base-disabled-2.sqlite") == ac_rows(
        tmp_path / "base-adaptive-2.sqlite")


def test_run_worker_preserves_base_schedule_and_v03_every_cycle(tmp_path):
    base, extended = catalogues()
    for catalogue, expected in ((base, 3), (extended, 4)):
        store = Store(tmp_path / f"worker-{catalogue.id}.sqlite")
        transport = FakeTransport()
        tries = {"n": 0}

        def factory(_):
            tries["n"] += 1
            return transport

        run_worker(device(), factory, catalogue, store, cycles=1)
        assert len(transport.calls) == expected
        store.close()
