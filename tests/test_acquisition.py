from datetime import datetime, timezone
import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from ari_sofar.acquisition import acquire_cycle, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import load_settings, get_device
from ari_sofar.measurements import BlockResult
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
    assert transport.calls == [(0x0480, 62), (0x0584, 6), (0x0604, 6)]
    assert [b.outcome for b in blocks] == ["success", "communication_error", "success"]
    assert json.loads(store.db.execute("select raw_words_json from blocks where name='ac'").fetchone()[0]) == [0] * 62
    assert store.db.execute("select count(*) from measurements").fetchone()[0] > 0
    assert store.db.execute("select count(*) from measurements where name like 'pv%'").fetchone()[0] == 0
    store.close()


def test_v03_catalogue_appends_one_state_request_after_electrical_blocks(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    transport = FakeTransport()
    store = Store(tmp_path / "state.sqlite")
    _, blocks, _ = acquire_cycle(device, transport, catalogue, store)
    assert transport.calls == [(0x0480, 62), (0x0584, 6), (0x0604, 6),
                               (0x0404, 1)]
    assert [block.name for block in blocks] == ["ac", "pv", "battery", "state"]
    assert all(block.outcome == "success" for block in blocks)
    state = store.db.execute(
        "select value,catalogue_version,decoder_version from measurements "
        "where name='inverter_operating_state'").fetchone()
    assert state == (0.0, "0.3.0-candidate2", "ari-sofar-decoder/0.1.1")
    store.close()


def test_state_request_failure_does_not_block_electrical_acquisition(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    transport = FakeTransport(fail_at=0x0404)
    store = Store(tmp_path / "state-failure.sqlite")
    _, blocks, _ = acquire_cycle(device, transport, catalogue, store)
    assert [block.outcome for block in blocks] == [
        "success", "success", "success", "communication_error"]
    assert store.db.execute(
        "select outcome,raw_words_json from blocks where name='state'").fetchone() == (
        "communication_error", None)
    assert store.db.execute(
        "select count(*) from measurements where name='inverter_operating_state'"
    ).fetchone()[0] == 0
    # The electrical rows survive the state failure.
    assert store.db.execute(
        "select count(*) from measurements where name like 'inverter_active_power%'"
    ).fetchone()[0] > 0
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
    assert row[0] == "ari-sofar-decoder/0.1.1"
    assert row[1] == "0.2.0"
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


def test_independent_device_workers_share_one_database(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    devices = [get_device(settings, "inverter_lab")]
    # A copied identity models a second separately configured logger/worker.
    devices.append(replace(devices[0], id="second-device"))
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    stores = [Store(tmp_path / "shared.sqlite") for _ in devices]
    threads = [threading.Thread(target=run_worker, args=(d, lambda _: FakeTransport(),
                catalogue, store, 1)) for d, store in zip(devices, stores)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert stores[0].db.execute("select distinct device_id from cycles order by device_id").fetchall() == [
        ("inverter_lab",), ("second-device",)]
    for store in stores:
        store.close()


def test_workers_serialize_requests_for_shared_physical_logger(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    first = get_device(settings, "inverter_lab")
    second = replace(first, id="second-device")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    stores = [Store(tmp_path / "serialized-shared.sqlite") for _ in range(2)]
    guard = threading.Lock()
    active = [0]
    max_active = [0]
    class ConcurrentTransport:
        def read_holding_registers(self, address, count):
            with guard:
                active[0] += 1
                max_active[0] = max(max_active[0], active[0])
            time.sleep(0.002)
            with guard:
                active[0] -= 1
            return [0] * count
        def disconnect(self): pass
    threads = [threading.Thread(target=run_worker,
              args=(d, lambda _: ConcurrentTransport(), catalogue, s, 1))
              for d, s in zip((first, second), stores)]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert max_active[0] == 1
    assert stores[0].db.execute("select count(*) from blocks").fetchone()[0] == 6
    for store in stores: store.close()


def test_bounded_worker_records_connection_failure_and_terminates(tmp_path, monkeypatch):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "reconnect.sqlite")
    attempts = []
    def factory(_):
        attempts.append(1)
        raise OSError("connection unavailable")
    monkeypatch.setattr("ari_sofar.acquisition.time.sleep", lambda _: None)
    assert run_worker(device, factory, catalogue, store, cycles=1) == 1
    assert len(attempts) == 1
    assert store.db.execute("select outcome from blocks").fetchone()[0] == "connection_error"
    store.close()


def test_local_configuration_failure_is_not_communication_failure(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "config-failure.sqlite")
    run_worker(device, lambda _: (_ for _ in ()).throw(ValueError("bad transport config")),
               catalogue, store, cycles=1)
    assert store.db.execute("select communication_outcome from cycles").fetchone()[0] == "configuration_error"
    assert store.db.execute("select outcome from blocks").fetchone()[0] == "configuration_error"
    store.close()


def test_raw_block_survives_decoder_failure(tmp_path, monkeypatch):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "decoder-failure.sqlite")
    monkeypatch.setattr("ari_sofar.acquisition.decode_block",
                        lambda *_: (_ for _ in ()).throw(ValueError("decoder injected")))
    _, blocks, _ = acquire_cycle(device, FakeTransport(), catalogue, store)
    assert blocks[0].outcome == "success"
    assert blocks[0].decoding_outcome == "error"
    assert blocks[0].storage_outcome == "success"
    row = store.db.execute("select outcome,decode_outcome,decode_error,raw_words_json from blocks where name='ac'").fetchone()
    assert row[0:3] == ("success", "error", "ValueError: decoder injected")
    assert json.loads(row[3]) == [0] * 62
    assert store.db.execute("select count(*) from measurements").fetchone()[0] == 0
    store.close()


def test_raw_block_survives_decoded_insert_failure(tmp_path, monkeypatch):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "insert-failure.sqlite")
    def fail_insert(*args, **kwargs):
        raise OSError("injected insert failure")
    monkeypatch.setattr(store, "add_measurements", fail_insert)
    acquire_cycle(device, FakeTransport(), catalogue, store)
    row = store.db.execute("select outcome,decode_outcome,storage_outcome,storage_error,raw_words_json from blocks where name='ac'").fetchone()
    assert row[:4] == ("success", "success", "decoded_insert_error", "OSError: injected insert failure")
    assert json.loads(row[4]) == [0] * 62
    store.close()


def test_unavailable_device_does_not_stop_valid_device(tmp_path, monkeypatch):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    other = replace(device, id="other")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "shared-available.sqlite")
    monkeypatch.setattr("ari_sofar.acquisition.time.sleep", lambda _: None)
    run_worker(device, lambda _: (_ for _ in ()).throw(OSError("offline")), catalogue, store, 1)
    run_worker(other, lambda _: FakeTransport(), catalogue, store, 1)
    assert store.db.execute("select device_id,communication_outcome from cycles order by device_id").fetchall() == [
        ("inverter_lab", "connection_error"), ("other", "success")]
    store.close()


def test_identical_measurements_are_preserved_and_provenanced(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "identical.sqlite")
    transport = FakeTransport()
    acquire_cycle(device, transport, catalogue, store)
    acquire_cycle(device, transport, catalogue, store)
    assert store.db.execute("select distinct catalogue_compatibility_status from cycles").fetchone()[0] == \
        "compatible_unverified_wildcard"
    assert store.db.execute("select count(*) from measurements where name='ac_frequency'").fetchone()[0] == 2
    state = store.freshness(device.id)
    assert state["ac"] == "successful_identical"
    cols = {r[1] for r in store.db.execute("pragma table_info(measurements)")}
    assert {"block_id", "request_started_at", "response_received_at", "communication_latency_ms",
            "catalogue_id", "catalogue_version", "decoder_version", "validation_status",
            "sign_status"} <= cols
    store.close()


def test_changed_successful_measurement_is_explicit(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "changed.sqlite")
    class Values(FakeTransport):
        def __init__(self, value):
            super().__init__()
            self.value = value
        def read_holding_registers(self, address, count):
            return [self.value] * count
    acquire_cycle(device, Values(0), catalogue, store)
    acquire_cycle(device, Values(1), catalogue, store)
    assert store.freshness(device.id)["ac"] == "successful_changed"
    store.close()


def test_freshness_timeout_and_outdated_are_explicit(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "freshness.sqlite")
    acquire_cycle(device, FakeTransport(fail_at=0x0584), catalogue, store)
    assert store.freshness(device.id)["pv"] == "communication_timeout"
    future = datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1)
    assert store.freshness(device.id, now=future)["ac"] == "outdated_last_success"
    store.close()


def test_unmapped_successful_block_is_unverified_not_zero_filled(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    device = get_device(settings, "inverter_lab")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    store = Store(tmp_path / "unverified.sqlite")
    now = datetime.now(timezone.utc)
    cycle = "unmapped-cycle"
    store.begin_cycle(cycle, device.id, now.isoformat(), catalogue.id, catalogue.version,
                      "decoder-test")
    block = BlockResult("unmapped", 0x7000, 1, now, now, 0.1, (123,), "success")
    block_id = store.add_block(cycle, device.id, block, catalogue.id, catalogue.version, "decoder-test")
    store.set_decode_outcome(block_id, "success")
    store.finish_cycle(cycle, now.isoformat(), False, "success")
    assert store.freshness(device.id)["unmapped"] == "unverified_register_functionality"
    assert store.db.execute("select count(*) from measurements").fetchone()[0] == 0
    store.close()
