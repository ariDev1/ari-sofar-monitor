"""Synthetic-only tests for the v0.6.4 extended diagnostics layer."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

import asyncio
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.acquisition import BLOCKS, run_worker
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device, Settings, load_settings
from ari_sofar.diagnostics import (DiagnosticsJob, load_diagnostic_catalogue,
                                   interpret_battery_total_power,
                                   supported_block_runs)
from ari_sofar.faults import (FAULT_BITS, FAULT_MAP_VERSION, decode_fault_words,
                              fault_address_bit, fault_number)
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]
CATALOGUE = ROOT / "registers/sofar_g3_aux_122_candidate6.toml"
BASE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = replace(
    load_settings(ROOT / "config.example.toml").devices[0],
    id="inverter_test", address="127.0.0.1", port=18899, logger_serial=1,
    diagnostics_policy="adaptive",
    diagnostics_catalogue="registers/sofar_g3_aux_122_candidate6.toml")


def mask_words(base, addresses):
    value = 0
    for address in addresses:
        value |= 1 << (address - base)
    return tuple((value >> shift) & 0xffff for shift in (48, 32, 16, 0))


def diagnostic_catalogue():
    return load_diagnostic_catalogue(CATALOGUE)


class FakeTransport:
    def __init__(self, *, mask_overrides=None, fault_words=None,
                 energy_words=None, bms_words=None, internal_words=None,
                 fail_addresses=()):
        self.calls = []
        self.mask_overrides = mask_overrides or {}
        self.fault_words = fault_words or {}
        self.energy_words = energy_words or {}
        self.bms_words = bms_words or {}
        self.internal_words = internal_words or {}
        self.fail_addresses = set(fail_addresses)

    def _mask(self, address):
        if address in self.mask_overrides:
            return self.mask_overrides[address]
        # Default: all documented target addresses in the relevant mask are valid.
        targets = {
            0x0400: list(range(0x0400, 0x0440)),
            0x06C0: list(range(0x06C0, 0x0700)),
            0x0680: list(range(0x0680, 0x06C0)),
            0x9000: list(range(0x9000, 0x9040)),
            0x0640: list(range(0x0640, 0x0680)),
            0x1040: list(range(0x1040, 0x1080)),
        }[address]
        return mask_words(address, targets)

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address in self.fail_addresses:
            raise OSError("synthetic failure")
        if address in (0x0400, 0x06C0, 0x0680, 0x9000, 0x0640, 0x1040):
            return list(self._mask(address))
        if 0x0405 <= address < 0x0417:
            return [self.fault_words.get(address + offset, 0) for offset in range(count)]
        if 0x0432 <= address < 0x043E:
            return [self.fault_words.get(address + offset, 0) for offset in range(count)]
        if address == 0x0684:
            return [self.energy_words.get(address + offset, 0) for offset in range(count)]
        if address == 0x900E:
            return [self.bms_words.get(address + offset, 0) for offset in range(count)]
        if address in (0x06C4, 0x06CD):
            return [self.internal_words.get(address + offset, 0) for offset in range(count)]
        return [0] * count

    def disconnect(self):
        pass


def run_plan(tmp_path, plan_names, transport, *, mask_only=False, steps=20,
             deadline_offset=10.0):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        job = DiagnosticsJob(diagnostic_catalogue(), plan_names=plan_names,
                             mask_only=mask_only)
        now = 100.0
        for _ in range(steps):
            job.clock = lambda: now
            job.step(DEVICE, transport, store, next_deadline=now + deadline_offset)
            now += 0.01
        return store, job
    finally:
        store.close()


def test_candidate6_is_immutable_and_has_reviewed_definitions():
    catalogue = diagnostic_catalogue()
    assert catalogue.version == "0.5.0-candidate6"
    assert len(catalogue.definitions) == 150
    by_id = {definition.id: definition for definition in catalogue.definitions}
    assert by_id["realtime_sysinfo_mask"].address == 0x0400
    assert by_id["fault_word_1"].address == 0x0405
    assert by_id["fault_word_30"].address == 0x043D
    assert by_id["pv_energy_today"].scale == 0.01
    assert by_id["pv_energy_total"].scale == 0.1
    assert by_id["bms_total_current"].data_type == "I16"
    assert by_id["pcc_power_deviation"].address == 0x1069


def test_all_thirty_fault_word_definitions_have_the_documented_addresses():
    catalogue = diagnostic_catalogue()
    by_id = {definition.id: definition for definition in catalogue.definitions}
    for index in range(1, 19):
        assert by_id[f"fault_word_{index}"].address == 0x0405 + index - 1
    for index in range(19, 31):
        assert by_id[f"fault_word_{index}"].address == 0x0432 + index - 19


def test_zero_fault_words_are_a_measured_zero_not_unavailable():
    decoded = decode_fault_words({address: 0 for address in range(0x0405, 0x0417)})
    assert decoded["active"] == []
    assert decoded["unknown_active"] == []
    assert decoded["inactive_documented"] > 0
    assert decoded["read_word_count"] == 18


def test_fault_number_address_mapping_and_known_names():
    assert fault_address_bit(1) == (0x0405, 0)
    assert fault_address_bit(45) == (0x0407, 12)
    assert fault_address_bit(105) == (0x040B, 8)
    assert fault_address_bit(480) == (0x043D, 15)
    assert fault_number(0x0407, 12) == 45
    assert fault_number(0x043D, 15) == 480
    assert FAULT_BITS[45][0] == "CTDisconnect"
    assert FAULT_BITS[105][0] == "MeterCommFault"
    assert FAULT_BITS[157][0] == "BMS1CommFault"


def test_fault_decoder_preserves_unknown_bits():
    unknown_number = next(number for number in range(1, 481)
                          if number not in FAULT_BITS)
    address, bit = fault_address_bit(unknown_number)
    decoded = decode_fault_words({0x0405: 1, address: 1 << bit})
    assert decoded["map_version"] == FAULT_MAP_VERSION
    assert {entry["name"] for entry in decoded["active"]} == {"GridOVP"}
    assert decoded["unknown_active"][0]["fault_number"] == unknown_number
    assert decoded["unknown_active"][0]["interpreted"] is False


def test_supported_block_runs_never_include_unsupported_words():
    block = DiagnosticsJob(diagnostic_catalogue()).plans[0].blocks[0]
    words = mask_words(0x0400, [0x0400, 0x0401, 0x0402, 0x0403,
                                0x0405, 0x0406, 0x0407])
    assert supported_block_runs(block, words) == ((0x0405, 3),)


def test_fault_status_job_writes_raw_first_and_reports_known_and_unknown(tmp_path):
    unknown_number = next(number for number in range(1, 481)
                          if number not in FAULT_BITS)
    unknown_address, unknown_bit = fault_address_bit(unknown_number)
    transport = FakeTransport(fault_words={
        0x0405: 1,  # Fault1 GridOVP
        0x0407: 1 << 12,  # Fault45 CTDisconnect
        0x040B: 1 << 8,  # Fault105 MeterCommFault
        unknown_address: 1 << unknown_bit,
    })
    store, job = run_plan(tmp_path, ("fault_status",), transport)
    store = Store(tmp_path / "evidence.sqlite")
    try:
        snapshots = store.db.execute(
            "SELECT * FROM auxiliary_snapshots WHERE kind='diagnostics_fault_status'"
        ).fetchall()
        assert len(snapshots) == 1
        blocks = store.db.execute(
            "SELECT * FROM auxiliary_blocks WHERE snapshot_id=? ORDER BY block_id",
            (snapshots[0][0],)).fetchall()
        assert [row[2] for row in blocks] == ["realtime_sysinfo_mask",
                                              "fault_words_1_18",
                                              "fault_words_19_30"]
        values = store.db.execute(
            "SELECT v.value_json FROM auxiliary_values v JOIN auxiliary_blocks b "
            "ON b.block_id=v.block_id WHERE b.snapshot_id=? AND b.parameter_id='fault_words_1_18'",
            (snapshots[0][0],)).fetchall()
        payload = json.loads(values[0][0])
        names = {entry["name"] for entry in payload["faults"]["active"]}
        assert {"GridOVP", "CTDisconnect", "MeterCommFault"} <= names
        assert payload["faults"]["unknown_active"][0]["interpreted"] is False
        assert payload["fault_map_version"] == FAULT_MAP_VERSION
    finally:
        store.close()


def test_mask_unsupported_faults_are_not_requested(tmp_path):
    # Self-bits only: the fault addresses are declared unsupported.
    transport = FakeTransport(mask_overrides={
        0x0400: mask_words(0x0400, [0x0400, 0x0401, 0x0402, 0x0403])})
    store, job = run_plan(tmp_path, ("fault_status",), transport)
    assert not any(0x0405 <= address <= 0x0416 for address, _ in transport.calls)
    store = Store(tmp_path / "evidence.sqlite")
    try:
        outcomes = [row[0] for row in store.db.execute(
            "SELECT outcome FROM auxiliary_blocks ORDER BY block_id")]
        assert "unsupported_by_mask" in outcomes
    finally:
        store.close()


def test_missing_mask_is_capability_unknown_and_faults_are_not_requested(tmp_path):
    transport = FakeTransport(fail_addresses=(0x0400,))
    run_plan(tmp_path, ("fault_status",), transport)
    assert not any(0x0405 <= address <= 0x0416 for address, _ in transport.calls)
    store = Store(tmp_path / "evidence.sqlite")
    try:
        outcomes = [row[0] for row in store.db.execute(
            "SELECT outcome FROM auxiliary_blocks ORDER BY block_id")]
        assert "capability_unknown" in outcomes
    finally:
        store.close()


def test_internal_diagnostics_scaling_and_sign_status(tmp_path):
    words = {0x06C4: 5, 0x06C5: 0xFFFF, 0x06C6: 10, 0x06C7: 20,
             0x06C8: 30, 0x06C9: 40, 0x06CA: 50, 0x06CB: 60,
             0x06CD: 4000, 0x06CE: 4100, 0x06CF: 4200, 0x06D0: 0xFFFE}
    run_plan(tmp_path, ("internal",), FakeTransport(internal_words=words))
    store = Store(tmp_path / "evidence.sqlite")
    try:
        rows = store.db.execute(
            "SELECT b.parameter_id,v.value_json FROM auxiliary_values v "
            "JOIN auxiliary_blocks b ON b.block_id=v.block_id "
            "WHERE b.parameter_id LIKE 'internal_%' ORDER BY b.block_id").fetchall()
        payloads = {row[0]: json.loads(row[1]) for row in rows}
        fields = {**payloads["internal_a"]["fields"], **payloads["internal_b"]["fields"]}
        assert fields["leakage_current"]["value"] == 5
        assert fields["bus_balance_current"]["value"] == -0.01
        assert fields["dc_current_r"]["value"] == 10
        assert fields["dc_voltage_r"]["value"] == 40
        assert fields["bus_voltage_positive"]["value"] == 400.0
        assert fields["buck_boost_current"]["value"] == -0.02
        assert fields["buck_boost_current"]["sign_status"] == "unresolved"
    finally:
        store.close()


def test_partial_fault_mask_splits_request(tmp_path):
    transport = FakeTransport(mask_overrides={
        0x0400: mask_words(0x0400, [0x0400, 0x0401, 0x0402, 0x0403,
                                    0x0405, 0x0406, 0x0407])})
    run_plan(tmp_path, ("fault_status",), transport)
    requests = [call for call in transport.calls if 0x0400 <= call[0] < 0x0440]
    assert (0x0405, 3) in requests
    assert all(not (0x0405 <= address and address + count > 0x0408)
               for address, count in requests if address >= 0x0405)


def test_deadline_defers_before_any_diagnostic_request(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        transport = FakeTransport()
        job = DiagnosticsJob(diagnostic_catalogue(), plan_names=("fault_status",))
        job.clock = lambda: 100.0
        job.step(DEVICE, transport, store, next_deadline=100.01)
        assert transport.calls == []
        assert job.last_decision["status"] == "deferred_for_electrical_priority"
        job.step(DEVICE, transport, store, next_deadline=110.0)
        assert transport.calls and transport.calls[0] == (0x0400, 4)
    finally:
        store.close()


def test_energy_block_uses_documented_u32_order_and_scales(tmp_path):
    words = {
        0x0684: 0, 0x0685: 123,       # 1.23 kWh today
        0x0686: 0, 0x0687: 45,        # 4.5 kWh total
        0x0688: 0, 0x0689: 10,
        0x068A: 0, 0x068B: 20,
        0x068C: 0, 0x068D: 30,
        0x068E: 0, 0x068F: 40,
        0x0690: 0, 0x0691: 50,
        0x0692: 0, 0x0693: 60,
        0x0694: 0, 0x0695: 70,
        0x0696: 0, 0x0697: 80,
        0x0698: 0, 0x0699: 90,
        0x069A: 0, 0x069B: 100,
    }
    store, job = run_plan(tmp_path, ("energy",), FakeTransport(energy_words=words))
    store = Store(tmp_path / "evidence.sqlite")
    try:
        row = store.db.execute(
            "SELECT v.value_json FROM auxiliary_values v JOIN auxiliary_blocks b "
            "ON b.block_id=v.block_id WHERE b.parameter_id='energy_statistics'"
        ).fetchone()
        payload = json.loads(row[0])
        assert payload["fields"]["pv_energy_today"]["value"] == 1.23
        assert payload["fields"]["pv_energy_total"]["value"] == 4.5
        assert payload["fields"]["grid_purchase_daily"]["value"] == 0.3
        assert payload["fields"]["battery_discharge_total_lifetime"]["value"] == 10.0
        assert payload["fields"]["pv_energy_today"]["raw_words"] == [0, 123]
    finally:
        store.close()


def test_bms_current_sign_and_protection_bits_remain_unresolved(tmp_path):
    words = {0x900E: 50, 0x900F: 4000, 0x9010: 0xFFFF,
             0x9011: 250, 0x9012: 88, 0x9013: 99,
             0x9014: 0x0001, 0x9015: 0x8000,
             0x9018: 0x56, 0x9019: 1, 0x901A: 2, 0x901B: 3}
    run_plan(tmp_path, ("bms",), FakeTransport(bms_words=words))
    store = Store(tmp_path / "evidence.sqlite")
    try:
        row = store.db.execute(
            "SELECT v.value_json FROM auxiliary_values v JOIN auxiliary_blocks b "
            "ON b.block_id=v.block_id WHERE b.parameter_id='bms_realtime'"
        ).fetchone()
        payload = json.loads(row[0])
        current = payload["fields"]["bms_total_current"]
        assert current["value"] == -0.1
        assert current["sign_status"] == "unresolved"
        assert payload["fields"]["bms_protection_0"]["value"] == 1
        assert payload["fields"]["bms_protection_1"]["value"] == 0x8000
    finally:
        store.close()


def test_battery_total_power_is_a_separate_versioned_signed_layer():
    candidate = interpret_battery_total_power([0xFFFF])
    assert candidate["raw_word"] == 65535
    assert candidate["signed_i16_candidate"] == -1
    assert candidate["scaled_value_candidate"] == -0.1
    assert candidate["unit"] == "kW"
    assert candidate["decoder_version"] == "battery-total-power/1"
    assert candidate["status"] == "candidate_signed_interpretation"
    assert "I16" in candidate["source"]


def test_diagnostics_job_does_not_change_essential_blocks():
    assert BLOCKS == (("ac", 0x0480, 62), ("pv", 0x0584, 6),
                      ("battery", 0x0604, 6))


def test_run_worker_runs_diagnostics_only_after_essential_cycle(tmp_path):
    class EssentialFake(FakeTransport):
        def read_holding_registers(self, address, count):
            self.calls.append((address, count))
            if address in (0x0480, 0x0584, 0x0604):
                return [0] * count
            return super().read_holding_registers(address, count)

    store = Store(tmp_path / "worker.sqlite")
    try:
        transport = EssentialFake()
        device = replace(DEVICE, state_policy="disabled", dc_bus_policy="disabled")
        job = DiagnosticsJob(diagnostic_catalogue(), plan_names=("fault_status",),
                             mask_only=True)
        run_worker(device, lambda _: transport, BASE, store, cycles=2,
                   diagnostics_job=job)
        addresses = [address for address, _ in transport.calls]
        assert addresses[:3] == [0x0480, 0x0584, 0x0604]
        assert 0x0400 in addresses
        assert store.db.execute(
            "SELECT COUNT(*) FROM auxiliary_snapshots WHERE kind='diagnostics_fault_status'"
        ).fetchone()[0] == 1
    finally:
        store.close()


def test_communication_failure_creates_no_fabricated_fault_value(tmp_path):
    transport = FakeTransport(fail_addresses=(0x0405,))
    run_plan(tmp_path, ("fault_status",), transport)
    store = Store(tmp_path / "evidence.sqlite")
    try:
        row = store.db.execute(
            "SELECT b.outcome,b.raw_words_json FROM auxiliary_blocks b "
            "WHERE b.parameter_id='fault_words_1_18'").fetchone()
        assert row[0] == "communication_error"
        assert row[1] is None
        assert store.db.execute(
            "SELECT COUNT(*) FROM auxiliary_values v JOIN auxiliary_blocks b "
            "ON b.block_id=v.block_id WHERE b.parameter_id='fault_words_1_18'"
        ).fetchone()[0] == 0
    finally:
        store.close()


def test_local_value_storage_failure_is_not_a_communication_failure(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        transport = FakeTransport()
        job = DiagnosticsJob(diagnostic_catalogue(), plan_names=("fault_status",))
        job.clock = lambda: 100.0
        job.step(DEVICE, transport, store, next_deadline=110.0)  # mask
        def fail(*args, **kwargs):
            raise RuntimeError("synthetic local storage failure")
        store.add_auxiliary_value = fail
        result = job.step(DEVICE, transport, store, next_deadline=110.0)
        assert result.outcome == "success"
        assert result.decoding_outcome == "success"
        assert result.storage_outcome == "error"
        row = store.db.execute(
            "SELECT outcome,storage_outcome,raw_words_json FROM auxiliary_blocks "
            "WHERE parameter_id='fault_words_1_18'").fetchone()
        assert row[0] == "success" and row[1] == "error" and row[2] is not None
    finally:
        store.close()


def test_pcc_mode_exception_is_skipped_without_explicit_authorization(tmp_path):
    transport = FakeTransport()
    run_plan(tmp_path, ("pcc_source",), transport)
    assert (0x1062, 1) in transport.calls
    assert (0x1060, 1) not in transport.calls
    store = Store(tmp_path / "evidence.sqlite")
    try:
        row = store.db.execute(
            "SELECT outcome FROM auxiliary_blocks WHERE parameter_id='pcc_measurement_source_mode'"
        ).fetchone()
        assert row[0] == "mask_exception_not_authorized"
    finally:
        store.close()


def test_pcc_mode_exception_can_be_explicitly_enabled(tmp_path):
    transport = FakeTransport()
    store = Store(tmp_path / "evidence.sqlite")
    try:
        job = DiagnosticsJob(diagnostic_catalogue(), plan_names=("pcc_source",),
                             allow_pcc_mode_exception=True)
        now = 100.0
        for _ in range(10):
            job.clock = lambda: now
            job.step(DEVICE, transport, store, next_deadline=now + 10.0)
            now += 0.01
        assert (0x1060, 1) in transport.calls
    finally:
        store.close()


def test_extended_diagnostics_query_and_api_preserve_plan_provenance(tmp_path):
    transport = FakeTransport(fault_words={0x0407: 1 << 12})
    run_plan(tmp_path, ("fault_status",), transport)
    database = tmp_path / "evidence.sqlite"
    settings = Settings(str(database), "", (DEVICE,))
    query = EvidenceQueries(database).extended_diagnostics(DEVICE.id)
    assert "fault_status" in query["plans"]
    plan = query["plans"]["fault_status"]
    assert plan["interval_s"] == 60.0
    assert plan["snapshot"]["kind"] == "diagnostics_fault_status"
    assert any(block["parameter_id"] == "fault_words_1_18" for block in plan["blocks"])
    with sqlite3.connect(database) as db:
        db.execute("UPDATE auxiliary_snapshots SET completed_at=? WHERE kind=?",
                   ("2020-01-01T00:00:00+00:00", "diagnostics_fault_status"))
    stale = EvidenceQueries(database).extended_diagnostics(DEVICE.id)["plans"]["fault_status"]
    assert stale["stale"] is True

    async def check():
        app = create_app(settings, {DEVICE.id: BASE}, str(database), start_workers=False)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                f"/api/v1/devices/{DEVICE.id}/extended-diagnostics")
            assert response.status == 200
            payload = await response.json()
            assert payload["device_id"] == DEVICE.id
            assert payload["diagnostics_policy"] == "adaptive"
            assert "fault_status" in payload["plans"]
    asyncio.run(check())


def test_configuration_requires_a_catalogue_when_diagnostics_are_enabled(tmp_path):
    source = (ROOT / "config.example.toml").read_text()
    source = source.replace(
        'database = "ari-sofar.sqlite"', f'database = "{tmp_path / "evidence.sqlite"}"')
    source = source.replace('id = "inverter_home"',
                            'id = "inverter_home"').replace(
        "enabled = false", "enabled = false\ndiagnostics_policy = \"adaptive\"", 1)
    path = tmp_path / "config.toml"
    path.write_text(source)
    settings = load_settings(path)
    assert any("Invalid device fields" in reason for _, reason in settings.invalid_devices)
