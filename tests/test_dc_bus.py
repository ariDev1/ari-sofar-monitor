from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ari_sofar.acquisition import acquire_cycle, run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.scheduling import DcBusScheduler, StateScheduler
from ari_sofar.storage import Store
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]


class MaskTransport:
    def __init__(self, mask=(0, 504, 1, 65535), bus=6843, mask_fail=False,
                 fail_all=False, fail_after=None):
        self.calls = []
        self.mask = mask
        self.bus = bus
        self.mask_fail = mask_fail
        self.fail_all = fail_all
        self.fail_after = fail_after

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if self.fail_all or (self.fail_after is not None and
                             len(self.calls) > self.fail_after):
            raise TimeoutError("fixture failure")
        if address == 0x06C0:
            if self.mask_fail:
                raise TimeoutError("fixture mask failure")
            return list(self.mask)
        if address == 0x06CC:
            return [self.bus]
        words = [0] * count
        if address == 0x0480:
            # Synthetic AC blocks carry an all-supported capability mask;
            # internal mask/DC-bus capability gating is tested via 0x06C0.
            words[:4] = [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF]
        return words

    def disconnect(self):
        pass


def setup(tmp_path, **overrides):
    settings = load_settings(ROOT / "config.example.toml")
    base = get_device(settings, "inverter_lab")
    device = replace(base, dc_bus_policy="adaptive", dc_bus_margin_s=0.05,
                     dc_bus_latency_factor=2.0, dc_bus_max_deferrals=5,
                     **overrides)
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    return device, catalogue, Store(tmp_path / "dc.sqlite")


def test_dc_bus_catalogue_inherits_base_and_adds_only_0x06cc():
    base = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    extended = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    assert extended.id == "sofar_hyd_g3_v05"
    assert len(extended.definitions) == len(base.definitions) + 1
    assert extended.definitions[:len(base.definitions)] == base.definitions
    definition = extended.at(0x06CC)
    assert definition.id == "dc_bus_voltage"
    assert definition.count == 1 and definition.scale == 0.1
    assert definition.data_type == "U16" and definition.unit == "V"


def test_dc_bus_is_capability_gated_and_stored_with_raw_words(tmp_path):
    device, catalogue, store = setup(tmp_path)
    transport = MaskTransport()
    scheduler = DcBusScheduler(device, catalogue)
    acquire_cycle(device, transport, catalogue, store,
                  optional_schedulers=[scheduler],
                  next_deadline=scheduler.clock() + 1)
    assert transport.calls[3:5] == [(0x06C0, 4), (0x06CC, 1)]
    assert scheduler.mask_status == "supported"
    row = store.db.execute("""
        select raw_words_json,value,unit,catalogue_id,catalogue_version,
               semantic_status,decoder_version
        from measurements where name='dc_bus_voltage'
    """).fetchone()
    assert row[0] == '[6843]'
    assert abs(row[1] - 684.3) < 1e-9
    assert row[2:] == ('V', 'sofar_hyd_g3_v05', '0.5.0', 'provisional',
                       'ari-sofar-decoder/0.1.1')
    store.close()


def test_state_and_dc_bus_schedulers_are_independent(tmp_path):
    device, catalogue, store = setup(tmp_path, state_policy="adaptive")
    transport = MaskTransport()
    state = StateScheduler(device, catalogue)
    bus = DcBusScheduler(device, catalogue)
    acquire_cycle(device, transport, catalogue, store,
                  optional_schedulers=[state, bus],
                  next_deadline=state.clock() + 1)
    names = {row[0] for row in store.db.execute(
        "select name from measurements where name in "
        "('inverter_operating_state','dc_bus_voltage')")}
    assert names == {"inverter_operating_state", "dc_bus_voltage"}
    assert state.last_result["status"] == "acquired"
    assert bus.last_result["status"] == "acquired"
    assert state.last_success_at is not None
    assert bus.last_success_at is not None
    store.close()


def test_worker_acquires_dc_bus_after_essential_and_state_blocks(tmp_path):
    device, catalogue, store = setup(tmp_path, state_policy="adaptive")
    transport = MaskTransport()
    run_worker(device, lambda _: transport, catalogue, store, cycles=1)
    names = [name for name, _ in transport.calls]
    assert names[:3] == [0x0480, 0x0584, 0x0604]
    assert names[3] == 0x0404
    assert names[4:] == [0x06C0, 0x06CC]
    block_names = [row[0] for row in store.db.execute(
        "select name from blocks order by block_id")]
    assert block_names == ["ac", "pv", "battery", "state", "internal_mask",
                           "dc_bus_voltage"]
    store.close()


def test_mask_is_cached_across_cycles(tmp_path):
    device, catalogue, store = setup(tmp_path, dc_bus_interval_s=0.001)
    transport = MaskTransport()
    run_worker(device, lambda _: transport, catalogue, store, cycles=2)
    assert transport.calls.count((0x06C0, 4)) == 1
    assert transport.calls.count((0x06CC, 1)) == 2
    assert store.db.execute(
        "select count(*) from blocks where name='internal_mask'"
    ).fetchone()[0] == 1
    store.close()


def test_invalid_mask_self_bits_are_capability_unknown(tmp_path):
    device, catalogue, store = setup(tmp_path)
    transport = MaskTransport(mask=(0xFFFF, 0xFFFF, 0xFFFF, 0xFFF0))
    scheduler = DcBusScheduler(device, catalogue)
    acquire_cycle(device, transport, catalogue, store,
                  optional_schedulers=[scheduler],
                  next_deadline=scheduler.clock() + 1)
    assert (0x06CC, 1) not in transport.calls
    assert scheduler.mask_status == "capability_unknown"
    scheduler.set_mask((0, 504, 1))  # wrong width
    assert scheduler.mask_status == "capability_unknown"
    store.close()


def test_dc_bus_adaptive_target_interval_and_reconnect_invalidation(tmp_path):
    device, catalogue, store = setup(tmp_path, dc_bus_interval_s=5.0)
    scheduler = DcBusScheduler(device, catalogue)
    now = scheduler.clock()
    scheduler.set_mask((0, 504, 1, 65535), "t")
    assert scheduler.decide(now, now + 10, metadata_reserve=0)["request"] is True
    scheduler.record_attempt(now)
    assert scheduler.decide(now + 1, now + 10)["status"] == "not_due"
    assert scheduler.decide(now + 5, now + 10)["request"] is True
    scheduler.invalidate_capability()
    assert scheduler.mask_status == "not_acquired"
    assert scheduler.decide(now + 6, now + 10)["status"] == "capability_unknown"
    store.close()


def test_base_to_v05_history_and_energy_remain_continuous(tmp_path):
    settings = load_settings(ROOT / "config.example.toml")
    base_device = replace(get_device(settings, "inverter_lab"),
                          state_policy="disabled", dc_bus_policy="disabled")
    base = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    extended = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    database = tmp_path / "history.sqlite"
    store = Store(database)
    acquire_cycle(base_device, MaskTransport(), base, store)
    acquire_cycle(base_device, MaskTransport(), extended, store)
    store.close()
    now = datetime.now(timezone.utc)
    start = (now - timedelta(minutes=1)).isoformat()
    end = (now + timedelta(minutes=1)).isoformat()
    queries = EvidenceQueries(database)
    series = queries.series(base_device.id, "inverter_active_power_total",
                            start, end, 10)["samples"]
    assert {sample["catalogue_version"] for sample in series} == {
        "0.2.0", "0.5.0"}
    energy = queries.energy(base_device.id, "inverter_active_power_total",
                            start, end, 60)
    assert energy["status"] == "calculated"
    assert energy["sample_count"] == 2
    assert energy["coverage_seconds"] > 0


def test_reconnect_refreshes_capability_mask(tmp_path):
    device, catalogue, store = setup(tmp_path, dc_bus_interval_s=0.001)
    transports = []
    def factory(_):
        transport = MaskTransport(fail_after=5 if not transports else None)
        transports.append(transport)
        return transport
    run_worker(device, factory, catalogue, store, cycles=3)
    assert len(transports) == 2
    # The first connection acquires the mask, then fails all blocks; the
    # reconnect creates a new scheduler session and refreshes the mask.
    assert transports[0].calls.count((0x06C0, 4)) == 1
    assert transports[1].calls.count((0x06C0, 4)) == 1
    store.close()


def test_clear_mask_does_not_request_the_bus(tmp_path):
    device, catalogue, store = setup(tmp_path)
    transport = MaskTransport(mask=(0, 0, 0, 0x0FFF))
    scheduler = DcBusScheduler(device, catalogue)
    acquire_cycle(device, transport, catalogue, store,
                  optional_schedulers=[scheduler],
                  next_deadline=scheduler.clock() + 1)
    assert (0x06CC, 1) not in transport.calls
    assert scheduler.mask_status == "mask_declared_unsupported"
    assert store.db.execute(
        "select count(*) from measurements where name='dc_bus_voltage'"
    ).fetchone()[0] == 0
    store.close()


def test_unavailable_mask_is_unknown_and_no_bus_request(tmp_path):
    device, catalogue, store = setup(tmp_path)
    transport = MaskTransport(mask_fail=True)
    scheduler = DcBusScheduler(device, catalogue)
    acquire_cycle(device, transport, catalogue, store,
                  optional_schedulers=[scheduler],
                  next_deadline=scheduler.clock() + 1)
    assert (0x06CC, 1) not in transport.calls
    assert scheduler.mask_status == "capability_unknown"
    store.close()
