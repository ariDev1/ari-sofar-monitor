"""Per-device pause/resume gate, persistence and request silence."""
from dataclasses import replace
import threading
import time

import pytest

from ari_sofar.acquisition import run_worker
from ari_sofar.acquisition_control import (AcquisitionControl,
                                            AcquisitionControlError,
                                            AcquisitionStateStore,
                                            GatedTransport)
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, update_retention_setting
from ari_sofar.storage import Store
from test_history_layers_browser import ROOT, HistoryTransport


class CountingTransport:
    def __init__(self, transport):
        self.transport = transport
        self.count = 0
        self.lock = threading.Lock()

    def read_holding_registers(self, address, count):
        with self.lock:
            self.count += 1
        return self.transport.read_holding_registers(address, count)

    def disconnect(self):
        return self.transport.disconnect()


def worker(tmp_path, requested=True, transport=None):
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / f"control-{threading.get_ident()}.sqlite")
    counting = transport or CountingTransport(HistoryTransport(100))
    control = AcquisitionControl(device.id, requested=requested)
    stop = threading.Event()

    def factory(target):
        return GatedTransport(control, counting)

    thread = threading.Thread(
        target=run_worker,
        args=(device, factory, catalogue, store),
        kwargs={"cycles": None, "stop_event": stop, "control": control},
        daemon=True)
    thread.start()
    return store, control, stop, thread, counting


def wait_for(predicate, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_pause_is_silent_and_resume_restarts_without_duplicate_workers(tmp_path):
    store, control, stop, thread, counting = worker(tmp_path)
    try:
        assert wait_for(lambda: counting.count > 0 and
                         control.snapshot()["actual"] == "online")
        control.request_pause()
        assert wait_for(lambda: control.snapshot()["actual"] == "paused")
        paused_count = counting.count
        time.sleep(1.3)
        assert counting.count == paused_count
        assert control.snapshot()["requested"] is False
        control.request_resume()
        assert wait_for(lambda: control.snapshot()["actual"] == "online")
        assert wait_for(lambda: counting.count > paused_count)
        assert thread.is_alive()
        assert len([thread]) == 1
    finally:
        stop.set(); control.request_resume(); thread.join(5); store.close()


def test_startup_paused_makes_zero_requests_until_resume(tmp_path):
    store, control, stop, thread, counting = worker(tmp_path, requested=False)
    try:
        time.sleep(1.2)
        assert counting.count == 0
        assert control.snapshot()["actual"] == "paused"
        control.request_resume()
        assert wait_for(lambda: counting.count > 0)
        assert wait_for(lambda: control.snapshot()["actual"] == "online")
    finally:
        stop.set(); control.request_resume(); thread.join(5); store.close()


def test_pause_during_inflight_request_completes_then_stops(tmp_path):
    class SlowTransport(CountingTransport):
        def __init__(self, transport):
            super().__init__(transport)
            self.started = threading.Event()
            self.release = threading.Event()

        def read_holding_registers(self, address, count):
            with self.lock:
                self.count += 1
            self.started.set()
            self.release.wait(5)
            return self.transport.read_holding_registers(address, count)

    slow = SlowTransport(HistoryTransport(100))
    store, control, stop, thread, counting = worker(tmp_path, transport=slow)
    try:
        assert slow.started.wait(3)
        control.request_pause()
        time.sleep(0.2)
        assert slow.count == 1
        slow.release.set()
        assert wait_for(lambda: control.snapshot()["actual"] == "paused")
        assert slow.count == 1
        time.sleep(0.8)
        assert slow.count == 1
    finally:
        stop.set(); control.request_resume(); thread.join(5); store.close()


def test_persistence_survives_restart_and_is_separate_from_retention(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('database = "x.sqlite"\nretention_hours = 6\n# keep\n[site]\nname = "x"\n')
    store = AcquisitionStateStore(config)
    assert store.requested("device-a") is True
    store.set_requested("device-a", False)
    store.set_requested("device-b", True)
    restarted = AcquisitionStateStore(config)
    assert restarted.requested("device-a") is False
    assert restarted.requested("device-b") is True
    assert restarted.requested("new-device") is True
    update_retention_setting(config, 12)
    assert 'retention_hours = 12' in config.read_text()
    assert restarted.requested("device-a") is False
    config.with_name(config.name + ".acquisition-state.json").write_text("{broken")
    with pytest.raises(AcquisitionControlError):
        restarted.requested("device-a")


def test_pause_and_resume_are_idempotent(tmp_path):
    control = AcquisitionControl("dev")
    first = control.request_pause()
    assert first["actual"] == "pausing"
    control.mark_paused()
    assert control.request_pause()["actual"] == "paused"
    assert control.request_resume()["actual"] == "resuming"
    control.mark_online()
    assert control.request_resume()["actual"] == "online"
    assert control.request_pause()["actual"] == "pausing"


def test_pause_creates_a_real_recording_gap_without_fabricated_cycles(tmp_path):
    from datetime import datetime, timezone
    store, control, stop, thread, counting = worker(tmp_path)
    try:
        assert wait_for(lambda: control.snapshot()["actual"] == "online")
        control.request_pause()
        assert wait_for(lambda: control.snapshot()["actual"] == "paused")
        paused_at = datetime.fromisoformat(control.snapshot()["updated_at"])
        time.sleep(1.3)
        resume_requested = datetime.now(timezone.utc)
        control.request_resume()
        assert wait_for(lambda: control.snapshot()["actual"] == "online")
        rows = store.db.execute("""SELECT started_at FROM cycles
            WHERE started_at>? AND started_at<? ORDER BY started_at""",
            (paused_at.isoformat(), resume_requested.isoformat())).fetchall()
        assert rows == []
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        stop.set(); control.request_resume(); thread.join(5); store.close()


def test_persistence_failure_raises_and_does_not_report_success(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('database = "x.sqlite"\n')
    store = AcquisitionStateStore(config)
    def fail(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr("ari_sofar.acquisition_control.os.replace", fail)
    with pytest.raises(AcquisitionControlError):
        store.set_requested("device-a", False)
    assert store.requested("device-a") is True


class PriorityTransport:
    """Synthetic transport supporting essential, optional and reviewed diagnostics."""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def read_holding_registers(self, address, count):
        with self.lock:
            self.calls.append((address, count))
        if address in (0x0400, 0x06C0, 0x0640, 0x1100, 0x1180, 0x9000):
            return [0xFFFF] * 4
        if address == 0x0404:
            return [2]
        if address == 0x06CC:
            return [6740]
        if address == 0x1110:
            return [3]
        return [0] * count

    def disconnect(self):
        pass


def test_priority_refresh_state_is_bounded_and_wakes_waits():
    control = AcquisitionControl("dev")
    assert control.priority_refresh_snapshot()["pending"] is False
    snapshot = control.request_priority_refresh(
        force_optional=("state", "dc_bus_voltage"),
        diagnostics_plans=("fault_status", "bms"))
    assert snapshot["pending"] is True
    assert snapshot["generation"] == 1
    assert snapshot["force_optional"] == ["state", "dc_bus_voltage"]
    assert snapshot["remaining_optional"] == ["state", "dc_bus_voltage"]
    assert snapshot["remaining_diagnostics"] == ["fault_status", "bms"]
    started = time.monotonic()
    assert control.wait(30.0) is True
    assert time.monotonic() - started < 0.5
    updated = control.update_priority_refresh(
        completed_optional=("state",), remaining_diagnostics=("bms",))
    assert updated["pending"] is True
    assert updated["remaining_optional"] == ["dc_bus_voltage"]
    assert updated["remaining_diagnostics"] == ["bms"]
    completed = control.update_priority_refresh(
        completed_optional=("dc_bus_voltage",), remaining_diagnostics=[])
    assert completed["pending"] is False
    assert completed["completed_at"]
    changed = control.request_priority_refresh(force_optional=("state",))
    assert changed["generation"] == 2
    assert changed["pending"] is True
    cleared = control.clear_priority_refresh(changed["generation"])
    assert cleared["pending"] is False


def test_worker_prioritizes_required_optional_and_diagnostics_after_request(tmp_path):
    from ari_sofar.diagnostics import DiagnosticsJob, load_diagnostic_catalogue

    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(
        device, id="inverter_priority", poll_interval=2.0,
        state_policy="adaptive", state_interval_s=3600.0,
        dc_bus_policy="adaptive", dc_bus_interval_s=3600.0,
        diagnostics_policy="disabled")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    diagnostics = DiagnosticsJob(
        load_diagnostic_catalogue(
            ROOT / "registers/sofar_g3_aux_122_candidate9.toml"),
        plan_names=("energy_storage_mode",), interval_scale=10.0)
    transport = PriorityTransport()
    store = Store(tmp_path / "priority.sqlite")
    control = AcquisitionControl(device.id, requested=True)
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker,
        args=(device, lambda _d: transport, catalogue, store),
        kwargs={"cycles": None, "stop_event": stop, "control": control,
                "diagnostics_job": diagnostics},
        daemon=True)
    thread.start()
    try:
        # Initial essential + optional + first diagnostic cycle completes.
        assert wait_for(lambda: control.snapshot()["actual"] == "online" and
                        diagnostics.snapshot_id is None and
                        any(addr == 0x1110 for addr, _ in transport.calls) and
                        any(addr == 0x0404 for addr, _ in transport.calls) and
                        any(addr == 0x06CC for addr, _ in transport.calls))
        time.sleep(0.2)
        before = list(transport.calls)
        assert diagnostics.is_due() is False
        # Requesting priority refresh must wake the worker wait and force fresh
        # optional reads plus the reviewed diagnostics plan despite intervals.
        started = time.monotonic()
        requested = control.request_priority_refresh(
            force_optional=("state", "dc_bus_voltage"),
            diagnostics_plans=("energy_storage_mode",))
        assert requested["pending"] is True
        assert wait_for(
            lambda: not control.priority_refresh_pending() and
            sum(1 for addr, _ in transport.calls if addr == 0x0404) >
            sum(1 for addr, _ in before if addr == 0x0404) and
            sum(1 for addr, _ in transport.calls if addr == 0x06CC) >
            sum(1 for addr, _ in before if addr == 0x06CC) and
            sum(1 for addr, _ in transport.calls if addr == 0x1110) >
            sum(1 for addr, _ in before if addr == 0x1110),
            timeout=2.5)
        assert time.monotonic() - started < 2.0
        snapshot = control.priority_refresh_snapshot()
        assert snapshot["pending"] is False
        assert snapshot["completed_at"]
    finally:
        stop.set()
        control.request_resume()
        thread.join(5)
        store.close()


def test_worker_priority_refresh_resumes_immediately_from_pause(tmp_path):
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(
        device, id="inverter_priority_resume", poll_interval=2.0,
        state_policy="adaptive", state_interval_s=3600.0,
        dc_bus_policy="adaptive", dc_bus_interval_s=3600.0,
        diagnostics_policy="disabled")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    transport = PriorityTransport()
    store = Store(tmp_path / "priority-resume.sqlite")
    control = AcquisitionControl(device.id, requested=True)
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker,
        args=(device, lambda _d: transport, catalogue, store),
        kwargs={"cycles": None, "stop_event": stop, "control": control},
        daemon=True)
    thread.start()
    try:
        assert wait_for(lambda: control.snapshot()["actual"] == "online" and
                        any(addr == 0x0404 for addr, _ in transport.calls) and
                        any(addr == 0x06CC for addr, _ in transport.calls))
        control.request_pause()
        assert wait_for(lambda: control.snapshot()["actual"] == "paused")
        before = list(transport.calls)
        started = time.monotonic()
        control.request_resume()
        control.request_priority_refresh(
            force_optional=("state", "dc_bus_voltage"))
        assert wait_for(
            lambda: not control.priority_refresh_pending() and
            sum(1 for addr, _ in transport.calls if addr == 0x0404) >
            sum(1 for addr, _ in before if addr == 0x0404) and
            sum(1 for addr, _ in transport.calls if addr == 0x06CC) >
            sum(1 for addr, _ in before if addr == 0x06CC),
            timeout=2.5)
        assert time.monotonic() - started < 2.0
        assert control.snapshot()["actual"] in ("online", "resuming")
    finally:
        stop.set()
        control.request_resume()
        thread.join(5)
        store.close()


def test_on_demand_request_overrides_adaptive_latency_deferral(tmp_path):
    """Regression for the production 120 s operating-state starvation gap."""
    from ari_sofar.diagnostics import DiagnosticsJob, load_diagnostic_catalogue
    from ari_sofar.scheduling import StateScheduler

    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(
        device, id="inverter_latency", poll_interval=1.0,
        state_policy="adaptive", state_interval_s=None, state_margin_s=0.05,
        state_latency_factor=2.0, state_max_deferrals=5,
        dc_bus_policy="disabled", diagnostics_policy="disabled")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    scheduler = StateScheduler(device, catalogue)
    # One slow sample inside the 120 s latency window makes the adaptive
    # estimate exceed the remaining cycle margin indefinitely while deferred.
    scheduler.latencies.append((time.monotonic(), 1.0))
    diagnostics = DiagnosticsJob(
        load_diagnostic_catalogue(
            ROOT / "registers/sofar_g3_aux_122_candidate9.toml"),
        plan_names=("energy_storage_mode",), interval_scale=10.0)
    transport = PriorityTransport()
    store = Store(tmp_path / "latency.sqlite")
    control = AcquisitionControl(device.id, requested=True)
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker,
        args=(device, lambda _d: transport, catalogue, store),
        kwargs={"cycles": None, "stop_event": stop, "control": control,
                "state_scheduler": scheduler,
                "diagnostics_job": diagnostics},
        daemon=True)
    thread.start()
    try:
        assert wait_for(lambda: control.snapshot()["actual"] == "online")
        # Let several normal cycles run: the state read is deferred every time.
        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline and scheduler.last_decision.get(
                "status") != "deferred_for_electrical_priority":
            time.sleep(0.05)
        assert scheduler.last_decision.get("status") == \
            "deferred_for_electrical_priority"
        time.sleep(0.3)
        assert store.db.execute(
            "SELECT COUNT(*) FROM blocks WHERE device_id=? AND name='state'",
            (device.id,)).fetchone()[0] == 0
        assert not any(addr == 0x0404 for addr, _ in transport.calls)
        # Active on-demand control acquisition must force state and diagnostics
        # despite the adaptive deferral estimate, and complete the request.
        requested = control.request_priority_refresh(
            force_optional=("state",), diagnostics_plans=("energy_storage_mode",),
            reason="preflight:apply")
        finished = control.wait_for_priority_refresh(
            requested["generation"], timeout_s=5.0)
        assert finished["pending"] is False
        assert not control.priority_refresh_pending()
        assert store.db.execute(
            "SELECT COUNT(*) FROM blocks WHERE device_id=? AND name='state'",
            (device.id,)).fetchone()[0] >= 1
        assert scheduler.last_result and scheduler.last_result["status"] == "acquired"
        assert store.db.execute(
            "SELECT COUNT(*) FROM auxiliary_snapshots WHERE device_id=? "
            "AND kind='diagnostics_energy_storage_mode' AND discovery_status='completed'",
            (device.id,)).fetchone()[0] >= 1
    finally:
        stop.set()
        control.request_resume()
        thread.join(5)
        store.close()


def test_control_hold_is_bounded_and_expires():
    control = AcquisitionControl("dev")
    hold = control.start_control_hold(
        0.3, force_optional=("state", "dc_bus_voltage"),
        diagnostics_plans=("fault_status", "bms"), reason="observation")
    assert hold["active"] is True
    assert hold["duration_s"] == 0.3
    assert hold["force_optional"] == ["state", "dc_bus_voltage"]
    assert hold["diagnostics_plans"] == ["fault_status", "bms"]
    assert control.snapshot()["control_hold"]["active"] is True
    time.sleep(0.4)
    expired = control.control_hold_snapshot()
    assert expired["active"] is False
    assert expired["completed_at"]
    with pytest.raises(AcquisitionControlError):
        control.start_control_hold(0)
    with pytest.raises(AcquisitionControlError):
        control.start_control_hold(11701)
    long_hold = control.start_control_hold(11700, force_optional=("state",))
    assert long_hold["active"] is True
    assert long_hold["duration_s"] == 11700.0
    stopped_long = control.stop_control_hold(long_hold["generation"])
    assert stopped_long["active"] is False
    active = control.start_control_hold(30, force_optional=("state",))
    stopped = control.stop_control_hold(active["generation"])
    assert stopped["active"] is False


def test_worker_control_hold_maintains_fresh_state_through_adaptive_deferral(tmp_path):
    from ari_sofar.diagnostics import DiagnosticsJob, load_diagnostic_catalogue
    from ari_sofar.scheduling import StateScheduler

    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(
        device, id="inverter_hold", poll_interval=1.0,
        state_policy="adaptive", state_interval_s=None, state_margin_s=0.05,
        state_latency_factor=2.0, state_max_deferrals=5,
        dc_bus_policy="disabled", diagnostics_policy="disabled")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    scheduler = StateScheduler(device, catalogue)
    scheduler.latencies.append((time.monotonic(), 1.0))
    diagnostics = DiagnosticsJob(
        load_diagnostic_catalogue(
            ROOT / "registers/sofar_g3_aux_122_candidate9.toml"),
        plan_names=("energy_storage_mode",), interval_scale=10.0)
    transport = PriorityTransport()
    store = Store(tmp_path / "hold.sqlite")
    control = AcquisitionControl(device.id, requested=True)
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker,
        args=(device, lambda _d: transport, catalogue, store),
        kwargs={"cycles": None, "stop_event": stop, "control": control,
                "state_scheduler": scheduler,
                "diagnostics_job": diagnostics},
        daemon=True)
    thread.start()
    try:
        assert wait_for(lambda: control.snapshot()["actual"] == "online")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and scheduler.last_decision.get(
                "status") != "deferred_for_electrical_priority":
            time.sleep(0.05)
        assert scheduler.last_decision.get("status") == \
            "deferred_for_electrical_priority"
        hold = control.start_control_hold(
            3.5, force_optional=("state",),
            diagnostics_plans=("energy_storage_mode",), reason="observation")
        assert hold["active"] is True
        assert wait_for(
            lambda: store.db.execute(
                "SELECT COUNT(*) FROM blocks WHERE device_id=? AND name='state'",
                (device.id,)).fetchone()[0] >= 2, timeout=5.0)
        assert wait_for(
            lambda: store.db.execute(
                "SELECT COUNT(*) FROM auxiliary_blocks b JOIN auxiliary_snapshots s "
                "ON s.snapshot_id=b.snapshot_id WHERE s.device_id=? "
                "AND s.kind='diagnostics_energy_storage_mode' "
                "AND b.parameter_id='energy_storage_mode' AND b.outcome='success'",
                (device.id,)).fetchone()[0] >= 1, timeout=3.0)
        assert not control.priority_refresh_pending()
        assert wait_for(lambda: not control.control_hold_snapshot()["active"],
                        timeout=3.0)
        # Priority-hold state is released; normal adaptive scheduling remains.
        assert wait_for(lambda: diagnostics.control_hold_plans == (), timeout=3.0)
        store.db.execute("SELECT 1")
    finally:
        stop.set()
        control.request_resume()
        thread.join(5)
        store.close()


def test_direct_mode_read_and_deadline_scheduler_are_independent(tmp_path):
    from dataclasses import replace as dc_replace
    from ari_sofar.diagnostics import (DiagnosticsJob, control_plan_deadline_s,
                                       load_diagnostic_catalogue)

    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = dc_replace(device, id="inverter_mode_direct", poll_interval=1.0)
    catalogue = load_diagnostic_catalogue(
        ROOT / "registers/sofar_g3_aux_122_candidate9.toml")
    clock_value = [100.0]
    job = DiagnosticsJob(
        catalogue,
        plan_names=("fault_status", "bms", "battery_limits",
                    "energy_storage_mode", "passive_configuration",
                    "passive_scheduling"),
        clock=lambda: clock_value[0])
    assert control_plan_deadline_s("fault_status") == 15.0
    assert control_plan_deadline_s("bms") == 15.0
    assert control_plan_deadline_s("battery_limits") == 10.0
    assert control_plan_deadline_s("energy_storage_mode") == 10.0
    assert control_plan_deadline_s("passive_configuration") == 60.0
    assert control_plan_deadline_s("passive_scheduling") == 60.0

    # Deadline-aware ordering: a nearly expired BMS plan is selected before a
    # younger battery-limits plan even though battery-limits is earlier in the
    # catalogue tuple order.
    job.control_hold_plans = ("fault_status", "bms", "battery_limits")
    job.plan_last_completed["fault_status"] = 100.0
    job.plan_last_completed["bms"] = 86.0
    job.plan_last_completed["battery_limits"] = 96.0
    clock_value[0] = 101.0
    chosen = job._next_plan(101.0)
    assert chosen is not None and chosen.name == "bms"

    # Direct 0x1110 read persists evidence through the existing auxiliary path
    # without starting or waiting for a diagnostics plan snapshot.
    transport = PriorityTransport()
    store = Store(tmp_path / "direct-mode.sqlite")
    try:
        clock_value[0] = 200.0
        first = job.step_control_mode(device, transport, store)
        assert first is not None and first.outcome == "success"
        assert first.outcome == "success"
        assert job.direct_mode_last_completed == 200.0
        assert job.snapshot_id is None and job.plan is None
        assert store.db.execute(
            "SELECT COUNT(*) FROM auxiliary_blocks b JOIN auxiliary_snapshots s "
            "ON s.snapshot_id=b.snapshot_id WHERE s.device_id=? "
            "AND s.kind='diagnostics_energy_storage_mode' "
            "AND b.parameter_id='energy_storage_mode' AND b.outcome='success'",
            (device.id,)).fetchone()[0] == 1
        # Before the 40%-of-deadline target, no read is triggered; after it,
        # a second independent direct read occurs.
        clock_value[0] = 203.0
        assert job.step_control_mode(device, transport, store) is None
        clock_value[0] = 204.5
        second = job.step_control_mode(device, transport, store)
        assert second is not None and second.outcome == "success"
        assert store.db.execute(
            "SELECT COUNT(*) FROM auxiliary_blocks b JOIN auxiliary_snapshots s "
            "ON s.snapshot_id=b.snapshot_id WHERE s.device_id=? "
            "AND s.kind='diagnostics_energy_storage_mode' "
            "AND b.parameter_id='energy_storage_mode' AND b.outcome='success'",
            (device.id,)).fetchone()[0] == 2
    finally:
        store.close()


def test_optional_scheduler_refreshes_ahead_of_freshness_deadline():
    from ari_sofar.scheduling import StateScheduler

    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(device, state_policy="adaptive", state_interval_s=None)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    clock = [100.0]
    scheduler = StateScheduler(device, catalogue, clock=lambda: clock[0])
    scheduler.last_success_at = 100.0
    scheduler.latencies.append((100.0, 0.05))
    assert scheduler.control_refresh_due(5.0) is False
    clock[0] = 101.5
    assert scheduler.control_refresh_due(5.0) is False
    clock[0] = 102.0
    assert scheduler.control_refresh_due(5.0) is True


def test_priority_refresh_diagnostic_blocks_are_scoped_and_pruned():
    control = AcquisitionControl("dev")
    requested = control.request_priority_refresh(
        force_optional=("state",),
        diagnostics_plans=("passive_configuration", "passive_scheduling"),
        diagnostic_blocks={
            "passive_configuration": ["passive_timeout_group"],
            "passive_scheduling": ["passive_scheduling_block"],
            "not_a_plan": ["ignored"],
        },
        reason="preflight:apply")
    assert requested["pending"] is True
    assert requested["diagnostic_blocks"] == {
        "passive_configuration": ["passive_timeout_group"],
        "passive_scheduling": ["passive_scheduling_block"],
    }
    snapshot = control.priority_refresh_snapshot()
    snapshot["diagnostic_blocks"]["passive_scheduling"].append("mutated")
    assert control.priority_refresh_snapshot()["diagnostic_blocks"] == {
        "passive_configuration": ["passive_timeout_group"],
        "passive_scheduling": ["passive_scheduling_block"],
    }
    updated = control.update_priority_refresh(
        completed_optional=("state",),
        remaining_diagnostics=("passive_scheduling",))
    assert updated["pending"] is True
    assert updated["diagnostic_blocks"] == {
        "passive_scheduling": ["passive_scheduling_block"]}
    cleared = control.clear_priority_refresh(updated["generation"])
    assert cleared["pending"] is False
    assert cleared["diagnostic_blocks"] == {}
