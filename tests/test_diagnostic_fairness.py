"""Fair, bounded scheduling tests for reviewed diagnostic plans."""
from dataclasses import replace
from pathlib import Path

from ari_sofar.devices import load_settings
from ari_sofar.diagnostics import (DiagnosticsJob, load_diagnostic_catalogue)
from ari_sofar.storage import Store

ROOT = Path(__file__).parents[1]
CANDIDATE10 = ROOT / "registers/sofar_g3_aux_122_candidate10.toml"
DEVICE = replace(
    load_settings(ROOT / "config.example.toml").devices[0],
    id="inverter_fairness", address="127.0.0.1", port=18899,
    logger_serial=1, diagnostics_policy="adaptive",
    diagnostics_catalogue="registers/sofar_g3_aux_122_candidate10.toml")


def _mask(base):
    value = 0
    for address in range(base, base + 64):
        value |= 1 << (address - base)
    return tuple((value >> shift) & 0xffff for shift in (48, 32, 16, 0))


class FairTransport:
    masks = {base: _mask(base) for base in
             (0x0400, 0x06C0, 0x0680, 0x9000, 0x0640, 0x1040, 0x1100, 0x1180)}

    def __init__(self):
        self.calls = []

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address in self.masks:
            return list(self.masks[address])
        return [0] * count

    def disconnect(self):
        pass


def test_due_plan_selection_uses_earliest_deadline_not_tuple_order():
    catalogue = load_diagnostic_catalogue(CANDIDATE10)
    job = DiagnosticsJob(
        catalogue,
        plan_names=("fault_status", "battery_limits", "bms",
                    "energy_storage_mode", "internal", "energy",
                    "pcc_source"),
        clock=lambda: 101.0)
    # pcc_source is last in tuple order but has the oldest due deadline.
    job.next_due.update({
        "fault_status": 100.5,
        "battery_limits": 99.0,
        "bms": 98.0,
        "energy_storage_mode": 97.0,
        "internal": 90.0,
        "energy": 80.0,
        "pcc_source": 60.0,
    })
    chosen = job._next_plan(101.0)
    assert chosen is not None and chosen.name == "pcc_source"
    # A future (not yet due) plan cannot be selected.
    job.clock = lambda: 59.0
    assert job._next_plan(59.0) is None


def test_fair_scheduler_serves_all_due_plans_without_starvation(tmp_path):
    catalogue = load_diagnostic_catalogue(CANDIDATE10)
    plans = tuple(plan.name for plan in DiagnosticsJob(catalogue).plans)
    assert "pcc_source" in plans and "battery_configured_limits" in plans
    transport = FairTransport()
    store = Store(tmp_path / "fairness.sqlite")
    try:
        now = 100.0
        job = DiagnosticsJob(catalogue, interval_scale=0.25,
                             clock=lambda: now)
        # Simulate 1,100 virtual seconds; all 5/10/60/300/3600 s plans are due
        # at least once under the scaled intervals. Tuple-order selection would
        # starve the tail plans behind the frequent head plans.
        for _ in range(2200):
            job.clock = lambda current=now: current
            job.step(DEVICE, transport, store, next_deadline=now + 10.0)
            now += 0.5
        counts = dict(store.db.execute(
            "SELECT kind, COUNT(*) FROM auxiliary_snapshots GROUP BY kind"))
        for plan in plans:
            kind = f"diagnostics_{plan}"
            assert counts.get(kind, 0) >= 1, (plan, counts)
        # Long-interval tail plans get more than the initial snapshot as their
        # scaled 300 s/3600 s deadlines become due despite short-plan load.
        assert counts["diagnostics_system"] >= 2
        assert counts["diagnostics_energy"] >= 2
        assert counts["diagnostics_internal"] >= 2
        assert counts["diagnostics_pcc_source"] >= 1
        assert counts["diagnostics_battery_configured_limits"] >= 1
    finally:
        store.close()
