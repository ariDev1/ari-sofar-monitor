"""Offline checks for the bounded physical-acceptance tool.

These tests never open a socket. They pin the allowlist normalisation that the
first Stage 1 attempt got wrong: ``acquisition.BLOCKS`` names its ranges as
``(name, address, count)`` triples, while the allowlist compares
``(address, count)`` intervals only.
"""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "diagnostics_acceptance", ROOT / "tools/diagnostics_acceptance.py")
acceptance = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(acceptance)


class FakeInner:
    """Records delegated FC03 requests; no network access."""

    def __init__(self):
        self.calls = []

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        return [0] * count

    def disconnect(self):
        pass


def test_reviewed_ranges_are_address_count_intervals():
    for stage in ("mask", "full"):
        ranges = acceptance.reviewed_ranges(stage)
        assert all(isinstance(item, tuple) and len(item) == 2 for item in ranges), stage
        assert all(isinstance(address, int) and isinstance(count, int)
                   for address, count in ranges), stage


def test_mask_stage_covers_essential_blocks_and_the_missing_mask():
    ranges = acceptance.reviewed_ranges("mask")
    for _name, address, count in acceptance.BLOCKS:
        assert (address, count) in ranges
    assert (0x0400, 4) in ranges
    # Stage 1 must not include any diagnostic block address.
    assert (0x0405, 18) not in ranges
    assert (0x0684, 24) not in ranges


def test_full_stage_covers_every_reviewed_plan_block_and_mask():
    ranges = acceptance.reviewed_ranges("full")
    for name, address, count in acceptance.BLOCKS:
        assert (address, count) in ranges, name
    for plan in acceptance.PLANS:
        for block in plan.blocks:
            assert (block.address, block.count) in ranges, block.name
            assert (block.mask_address, 4) in ranges, block.name


def test_allowlist_allows_reviewed_ranges_and_records_them():
    inner, recorder = FakeInner(), []
    transport = acceptance.AllowlistTransport(inner, acceptance.reviewed_ranges("mask"),
                                              recorder)
    assert transport.read_holding_registers(0x0480, 62) == [0] * 62
    assert transport.read_holding_registers(0x0400, 4) == [0] * 4
    assert inner.calls == [(0x0480, 62), (0x0400, 4)]
    assert [record["outcome"] for record in recorder] == ["success", "success"]


def test_allowlist_refuses_requests_outside_the_plan_without_delegating():
    inner, recorder, violations = FakeInner(), [], []
    transport = acceptance.AllowlistTransport(
        inner, acceptance.reviewed_ranges("mask"), recorder,
        on_violation=lambda address, count: violations.append((address, count)))
    with pytest.raises(ValueError):
        transport.read_holding_registers(0x0405, 18)
    with pytest.raises(ValueError):
        transport.read_holding_registers(0x1069, 1)
    assert inner.calls == []
    assert violations == [(0x0405, 18), (0x1069, 1)]
    assert recorder == []


def test_allowlist_rejects_a_malformed_allowlist_before_any_request():
    with pytest.raises(ValueError):
        acceptance.AllowlistTransport(FakeInner(), [("ac", 0x0480, 62)], [])


def test_output_ranges_serialise_as_json_strings():
    ranges = acceptance.reviewed_ranges("mask")
    payload = {"ranges": [[f"0x{address:04X}", count] for address, count in ranges]}
    document = json.loads(json.dumps(payload))
    assert ["0x0480", 62] in document["ranges"]
    assert ["0x0400", 4] in document["ranges"]


def test_device_evidence_summarises_plain_tuple_rows(tmp_path):
    """Store connections return tuples; the summary must still be dict-shaped."""
    from ari_sofar.measurements import BlockResult
    from ari_sofar.storage import Store

    store = Store(tmp_path / "acceptance.sqlite")
    at = acceptance.datetime.now(acceptance.timezone.utc)
    store.begin_cycle("cycle-1", "inverter_test", at.isoformat(), "c", "1", "d")
    store.add_block("cycle-1", "inverter_test",
                    BlockResult("ac", 0x0480, 4, at, at, 1, (1, 2, 3, 4), "success"))
    store.finish_cycle("cycle-1", at.isoformat())
    store.begin_auxiliary("snapshot-1", "inverter_test", "diagnostics_fault_status",
                          at.isoformat(), "sofar_g3_aux_122_research",
                          "0.5.0-candidate6", "ari-sofar-diagnostics/0.1.0")
    store.add_auxiliary_block("snapshot-1", "realtime_sysinfo_mask",
                              BlockResult("realtime_sysinfo_mask", 0x0400, 4, at, at, 1,
                                          (0x3FFF, 0xFFC1, 0x0581, 0xFFFF), "success"))
    store.finish_auxiliary("snapshot-1", at.isoformat(), status="completed")
    evidence = acceptance.device_evidence(store, "inverter_test")
    store.close()
    assert evidence["cycles"] == 1 and evidence["overruns"] == 0
    assert evidence["diagnostic_snapshots"][0]["kind"] == "diagnostics_fault_status"
    assert evidence["diagnostic_snapshots"][0]["discovery_status"] == "completed"
    assert evidence["diagnostic_blocks"][0]["parameter_id"] == "realtime_sysinfo_mask"
    assert json.loads(evidence["diagnostic_blocks"][0]["raw_words_json"]) == [
        0x3FFF, 0xFFC1, 0x0581, 0xFFFF]
