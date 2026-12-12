import importlib.util
from dataclasses import replace
from pathlib import Path
import sys
import time

import pytest

from ari_sofar.acquisition import acquisition_plan, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import Store

ROOT = Path(__file__).parents[1]


def load_module():
    spec = importlib.util.spec_from_file_location(
        "state_transition_acceptance",
        ROOT / "tools/state_transition_acceptance.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    def __init__(self, fail_at=None, fail_all=False):
        self.calls = []
        self.fail_at = fail_at
        self.fail_all = fail_all

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if self.fail_all or address == self.fail_at:
            raise TimeoutError("fixture timeout")
        return [2] * count if address == 0x0404 else [0] * count

    def disconnect(self):
        pass


class SlowTransport(FakeTransport):
    def __init__(self, delay=1.0):
        super().__init__()
        self.delay = delay

    def read_holding_registers(self, address, count):
        if address == 0x0480:
            time.sleep(self.delay)
        return super().read_holding_registers(address, count)


def device():
    settings = load_settings(ROOT / "config.example.toml")
    return get_device(settings, "inverter_lab")


def test_baseline_plan_and_metrics_are_separate_from_operational_db(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    transport = FakeTransport()
    database = tmp_path / "baseline.sqlite"
    metrics = module.run_device(
        device(), catalogue, database, "baseline", 2,
        transport_factory=lambda _: transport)
    assert transport.calls == [
        (0x0480, 62), (0x0584, 6), (0x0604, 6),
        (0x0480, 62), (0x0584, 6), (0x0604, 6)]
    assert metrics["cycles_completed"] == 2
    assert metrics["cycles_attempted"] == 2
    assert metrics["state"]["success"] == 0
    assert metrics["electrical"]["ac"]["success"] == 2
    assert metrics["scheduled_block_coverage"]["ac"] == 1
    assert metrics["temporal_acquisition_coverage"] == 1
    assert metrics["temporal_electrical_coverage"] == 1
    assert metrics["state_coverage"] == 0
    assert metrics["max_cycle_ms"] > 0
    assert metrics["request_span_summary_ms"]["count"] == 2
    assert metrics["cycle_duration_complete_summary_ms"]["count"] == 2
    assert metrics["cycle_start_interval_summary_ms"]["count"] == 1
    assert metrics["transport_interface_call_count"] == 6
    assert metrics["maximum_scheduled_block_count"] == 6
    assert metrics["interface_retry_count"] == 0
    assert metrics["unused_scheduled_capacity"] == 0
    assert metrics["wire_request_count_verified"] is False
    assert metrics["latency_summary"]["ac"]["count"] == 2
    assert metrics["unexpected_requests"] == []
    store = Store(database)
    try:
        assert store.db.execute("select count(*) from cycles").fetchone()[0] == 2
        assert store.db.execute(
            "select count(*) from auxiliary_snapshots").fetchone()[0] == 0
        assert store.db.execute(
            "select count(*) from measurements where name='inverter_operating_state'"
        ).fetchone()[0] == 0
    finally:
        store.close()


def test_extended_plan_acquires_state_with_provenance(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    transport = FakeTransport()
    metrics = module.run_device(
        device(), catalogue, tmp_path / "extended.sqlite", "extended", 2,
        transport_factory=lambda _: transport)
    assert transport.calls == [
        (0x0480, 62), (0x0584, 6), (0x0604, 6), (0x0404, 1),
        (0x0480, 62), (0x0584, 6), (0x0604, 6), (0x0404, 1)]
    assert metrics["state"]["success"] == 2
    assert metrics["state_coverage"] == 1
    assert metrics["state"]["measurements_stored"] == 2
    assert len(metrics["state"]["measurements"]) == 2
    state = metrics["state"]["measurements"][0]
    assert state["raw_words"] == [2]
    assert state["value"] == 2
    assert state["decoder_version"]
    assert metrics["state_request_offset_summary"]["count"] == 2
    assert metrics["state_response_offset_summary"]["count"] == 2
    assert metrics["state_age_at_cycle_start_summary_ms"]["count"] == 1
    assert metrics["state_age_at_cycle_completion_summary_ms"]["count"] == 2
    assert metrics["state_response_interval_summary_ms"]["count"] == 1
    assert metrics["same_cycle_state_coverage"] == 1
    assert state["cycle_completed_at"] is not None
    assert state["state_age_at_cycle_completion_ms"] is not None


def test_reused_acceptance_database_does_not_mix_runs(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    database = tmp_path / "reused.sqlite"
    first = module.run_device(
        device(), catalogue, database, "extended", 2,
        transport_factory=lambda _: FakeTransport())
    second = module.run_device(
        device(), catalogue, database, "extended", 1,
        transport_factory=lambda _: FakeTransport())
    assert len(first["state"]["measurements"]) == 2
    assert len(second["state"]["measurements"]) == 1
    assert second["cycles_completed"] == 1


def test_mode_catalogue_and_plan_are_validated_before_use():
    module = load_module()
    baseline = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    extended = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    assert module.validate_catalogue("baseline", baseline) == module.expected_plan(
        "baseline")
    assert module.validate_catalogue("extended", extended) == module.expected_plan(
        "extended")
    with pytest.raises(ValueError, match="does not match"):
        module.validate_catalogue("baseline", extended)
    with pytest.raises(ValueError, match="does not match"):
        module.validate_catalogue("extended", baseline)


def test_state_failure_isolated_from_electrical_success(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    transport = FakeTransport(fail_at=0x0404)
    metrics = module.run_device(
        device(), catalogue, tmp_path / "state-failure.sqlite", "extended", 2,
        transport_factory=lambda _: transport)
    assert metrics["cycles_completed"] == 2
    assert metrics["state"]["failed"] == 2
    assert metrics["state"]["success"] == 0
    assert metrics["electrical"]["ac"]["success"] == 2
    assert metrics["state"]["measurements"] == []


def test_bounded_termination_after_repeated_failures(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    metrics = module.run_device(
        device(), catalogue, tmp_path / "bounded.sqlite", "baseline", 5,
        transport_factory=lambda _: FakeTransport(fail_all=True),
        max_consecutive_failures=2)
    assert metrics["cycles_completed"] == 2
    assert metrics["terminated_reason"] == "repeated_communication_failures"
    assert metrics["cycles_attempted"] <= 5


def test_adaptive_mode_uses_temporary_proposed_settings(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    assert module.validate_catalogue("adaptive", catalogue) == module.expected_plan(
        "adaptive")
    metrics = module.run_device(
        device(), catalogue, tmp_path / "adaptive.sqlite", "adaptive", 2,
        transport_factory=lambda _: FakeTransport(), adaptive_margin=0.10)
    assert metrics["scheduler"]["state_policy"] == "adaptive"
    assert metrics["scheduler"]["settings"] == {
        "state_margin_s": 0.10, "state_latency_factor": 2.0,
        "state_max_deferrals": 5}
    assert metrics["scheduler"]["eligible_cycles"] >= 1
    assert metrics["scheduler"]["requested_state_reads"] >= 1
    assert "estimated_duration_s_summary" in metrics["scheduler"]
    assert "available_margin_s_summary" in metrics["scheduler"]
    assert metrics["state"]["success"] >= 1


def test_adaptive_margins_are_identity_based_and_budget_is_enforced():
    module = load_module()
    assert module.adaptive_margin_for("inverter_home") == 0.05
    assert module.adaptive_margin_for("inverter_lab") == 0.10
    with pytest.raises(ValueError, match="known device identity"):
        module.adaptive_margin_for("third-device")
    plan = module.expected_plan("adaptive")
    assert module.validate_interface_budget(60, plan, 2) == 480
    with pytest.raises(ValueError, match="exceed"):
        module.validate_interface_budget(61, plan, 2)
    with pytest.raises(ValueError, match="exceed"):
        module.validate_interface_budget(60, plan, 3)
    integrated = module.expected_plan("integrated")
    assert module.validate_interface_budget(
        30, integrated, 2, module.MAX_INTEGRATED_INTERFACE_CALLS) == 360
    with pytest.raises(ValueError, match="exceed"):
        module.validate_interface_budget(
            31, integrated, 2, module.MAX_INTEGRATED_INTERFACE_CALLS)


def test_adaptive_deferral_is_visible_without_fabricated_state_evidence(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    metrics = module.run_device(
        device(), catalogue, tmp_path / "deferred.sqlite", "adaptive", 1,
        transport_factory=lambda _: SlowTransport(1.0), adaptive_margin=0.05)
    assert metrics["electrical"]["ac"]["success"] == 1
    assert metrics["scheduler"]["deferred_cycles"] >= 1
    assert metrics["scheduler"]["requested_state_reads"] == 0
    assert metrics["state"]["success"] == 0
    assert metrics["state"]["measurements"] == []
    store = Store(tmp_path / "deferred.sqlite")
    try:
        assert store.db.execute(
            "select count(*) from blocks where name='state'").fetchone()[0] == 0
    finally:
        store.close()


def test_integrated_mode_requests_state_mask_and_bus(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    assert module.validate_catalogue("integrated", catalogue) == module.expected_plan(
        "integrated")

    class InternalTransport(FakeTransport):
        def read_holding_registers(self, address, count):
            self.calls.append((address, count))
            if address == 0x06C0:
                return [0, 504, 1, 65535]
            if address == 0x06CC:
                return [6843]
            if address == 0x0404:
                return [2]
            return [0] * count

    transport = InternalTransport()
    metrics = module.run_device(
        device(), catalogue, tmp_path / "integrated.sqlite", "integrated", 1,
        transport_factory=lambda _: transport, adaptive_margin=0.05)
    assert [(a, c) for a, c in transport.calls] == [
        (0x0480, 62), (0x0584, 6), (0x0604, 6), (0x0404, 1),
        (0x06C0, 4), (0x06CC, 1)]
    store = Store(tmp_path / "integrated.sqlite")
    try:
        names = {row[0] for row in store.db.execute(
            "select name from measurements where name in "
            "('inverter_operating_state','dc_bus_voltage')")}
        assert names == {"inverter_operating_state", "dc_bus_voltage"}
        assert store.db.execute(
            "select raw_words_json from measurements where name='dc_bus_voltage'"
        ).fetchone()[0] == "[6843]"
    finally:
        store.close()


def test_connection_failures_count_toward_the_approved_cycle_bound(tmp_path):
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    bounded_device = replace(device(), poll_interval=0.001)
    store = Store(tmp_path / "connect-failures.sqlite")
    def factory(_):
        raise OSError("fixture connection failure")
    try:
        attempts = run_worker(bounded_device, factory, catalogue, store, cycles=2)
    finally:
        store.close()
    assert attempts == 2


def test_allowlist_rejects_unapproved_requests():
    module = load_module()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    recorder = module.Recorder()
    unexpected = []
    wrapper = module.AllowlistTransport(
        FakeTransport(), acquisition_plan(catalogue), recorder, unexpected)
    with pytest.raises(ValueError, match="outside the reviewed plan"):
        wrapper.read_holding_registers(0x0404, 1)
    assert unexpected == [(0x0404, 1)]
    assert recorder.calls == []


def test_timing_statistics_and_database_isolation(tmp_path):
    module = load_module()
    stats = module.summarize([10.0, 20.0, 30.0, 40.0])
    assert stats == {"count": 4, "min": 10.0, "median": 25.0,
                     "p95": 40.0, "max": 40.0, "mean": 25.0}
    assert module.summarize([]) == {"count": 0}
    operational = "/tmp/operational.sqlite"
    with pytest.raises(ValueError, match="separate"):
        module.resolve_acceptance_database(operational, "baseline", operational)
    assert module.resolve_acceptance_database(
        None, "baseline", operational) != Path(operational)


def test_exclusive_ownership_confirmation_is_required(monkeypatch):
    module = load_module()
    monkeypatch.setattr(sys, "argv", [
        "state_transition_acceptance.py", "--config", "config.example.toml",
        "--mode", "baseline"])
    with pytest.raises(SystemExit):
        module.main()
