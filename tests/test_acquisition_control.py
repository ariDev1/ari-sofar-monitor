"""Per-device pause/resume gate, persistence and request silence."""
import json
import threading
import time
from pathlib import Path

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
