from datetime import datetime, timezone
import json
import threading
from dataclasses import replace
from pathlib import Path
from ari_sofar.acquisition import acquire_cycle, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import load_settings, get_device
from ari_sofar.storage import Store


ROOT = Path(__file__).parents[1]


class FakeTransport:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    def read_holding_registers(self, register_addr, quantity):
        self.calls.append((register_addr, quantity))
        if register_addr == self.fail_at:
            raise TimeoutError("fixture timeout")
        # Stable repeated blocks are valid evidence and must be retained as returned.
        return [0] * quantity

    def disconnect(self):
        pass


def test_serialized_blocks_and_partial_cycle(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    transport = FakeTransport(fail_at=0x0584)
    store = Store(tmp_path / "test.sqlite")
    _, blocks, _ = acquire_cycle(device, transport, catalogue, store)
    assert transport.calls == [(0x0484, 42), (0x0584, 6), (0x0604, 6)]
    assert [b.outcome for b in blocks] == ["success", "error", "success"]
    assert json.loads(store.db.execute("select raw_words_json from blocks where name='ac'").fetchone()[0]) == [0] * 42
    assert store.db.execute("select count(*) from measurements").fetchone()[0] > 0
    assert store.db.execute("select count(*) from measurements where name like 'pv%'").fetchone()[0] == 0
    store.close()


def test_repeated_values_and_decoder_traceability(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "repeat.sqlite")
    for _ in range(2):
        acquire_cycle(device, FakeTransport(), catalogue, store)
    assert store.db.execute("select count(*) from blocks where name='ac'").fetchone()[0] == 2
    row = store.db.execute("select decoder_version,catalogue_version,raw_words_json from measurements limit 1").fetchone()
    assert row[0] == "ari-sofar-decoder/0.1.0"
    assert row[1] == "0.1.0"
    assert row[2] == "[0]"
    store.close()


def test_short_poll_interval_records_overrun(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = replace(get_device(settings, "inverter_lab"), poll_interval=0.000001)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "overrun.sqlite")
    _, _, overrun = acquire_cycle(device, FakeTransport(), catalogue, store)
    assert overrun
    assert store.db.execute("select overrun from cycles").fetchone()[0] == 1
    store.close()


def test_independent_device_workers(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    devices = [get_device(settings, "inverter_lab")]
    # A copied identity models a second separately configured logger/worker.
    devices.append(replace(devices[0], id="second-device"))
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    stores = [Store(tmp_path / f"{d.id}.sqlite") for d in devices]
    threads = [threading.Thread(target=run_worker, args=(d, lambda _: FakeTransport(),
                catalogue, store, 1)) for d, store in zip(devices, stores)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [s.db.execute("select distinct device_id from cycles").fetchall() for s in stores] == [
        [("inverter_lab",)], [("second-device",)]]
    for store in stores:
        store.close()


def test_worker_reconnects_after_transport_factory_failure(tmp_path, monkeypatch):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "reconnect.sqlite")
    attempts = []
    def factory(_):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("connection unavailable")
        return FakeTransport()
    monkeypatch.setattr("ari_sofar.acquisition.time.sleep", lambda _: None)
    assert run_worker(device, factory, catalogue, store, cycles=1) == 1
    assert len(attempts) == 2
    store.close()
