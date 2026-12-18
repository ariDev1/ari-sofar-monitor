"""Phase 4.1 live-readiness, reviewed read-only scheduling and mapping tests.

All tests are synthetic/offline. No test opens a serial port, gateway or
physical inverter; every readiness result keeps physical control locked.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.control.bms import derive_battery_power_limit, evaluate_bms
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.faults import classify_bms_alarm_status, classify_fault_status
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.devices import Settings, load_settings
from ari_sofar.diagnostics import (CONTROL_HISTORY_FIELDS, CONTROL_PLANS,
                                   DiagnosticsJob, HISTORY_FIELDS,
                                   decode_diagnostic_block,
                                   load_diagnostic_catalogue)
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.gateway.config import GatewayConfigurationError, load_gateway_config
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]
CANDIDATE6 = ROOT / "registers/sofar_g3_aux_122_candidate6.toml"
CANDIDATE8 = ROOT / "registers/sofar_g3_aux_122_candidate8.toml"
BASE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = replace(
    load_settings(ROOT / "config.example.toml").devices[0],
    id="inverter_test", name="Test ARI", address="127.0.0.1", port=18899,
    logger_serial=1, diagnostics_policy="adaptive",
    diagnostics_catalogue="registers/sofar_g3_aux_122_candidate8.toml")


def mask_words(base, addresses):
    value = 0
    for address in addresses:
        value |= 1 << (address - base)
    return tuple((value >> shift) & 0xffff for shift in (48, 32, 16, 0))


class FakeControlTransport:
    def __init__(self, *, mask_overrides=None, fail_addresses=(),
                 passive_words=None, alarm_words=None, limit_words=None,
                 configured_words=None):
        self.calls = []
        self.mask_overrides = mask_overrides or {}
        self.fail_addresses = set(fail_addresses)
        self.passive_words = passive_words or [0, 0, 0, 0, 0, 100, 0, 100]
        self.alarm_words = alarm_words or [0x1000, 0]
        self.limit_words = limit_words or [266, 1333]
        self.configured_words = configured_words or [3500, 1400]

    def _mask(self, address):
        if address in self.mask_overrides:
            return self.mask_overrides[address]
        ranges = {
            0x0400: range(0x0400, 0x0440),
            0x06C0: range(0x06C0, 0x0700),
            0x0680: range(0x0680, 0x06C0),
            0x9000: range(0x9000, 0x9040),
            0x0640: range(0x0640, 0x0680),
            0x1040: range(0x1040, 0x1080),
            0x1100: range(0x1100, 0x1140),
            0x1180: range(0x1180, 0x11C0),
        }[address]
        return mask_words(address, ranges)

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address in self.fail_addresses:
            raise OSError("synthetic failure")
        if address in (0x0400, 0x06C0, 0x0680, 0x9000, 0x0640, 0x1040,
                       0x1100, 0x1180):
            return list(self._mask(address))
        if address == 0x0480:
            return [0] * count
        if address == 0x0584:
            return [0] * count
        if address == 0x0604:
            return [0, 0, 0, 0, 55, 100]
        if address == 0x0404:
            return [2]
        if address == 0x06CC:
            return [6700]
        if address == 0x0405:
            return [0] * count
        if address == 0x0432:
            return [0] * count
        if address == 0x0644:
            return list(self.limit_words[:count])
        if address == 0x900E:
            return [100, 4000, 10, 25, 55, 100, 0, 0x8000][:count]
        if address == 0x9016:
            return list(self.alarm_words[:count])
        if address == 0x104B:
            return list(self.configured_words[:count])
        if address == 0x1110:
            return [0]
        if address == 0x1184:
            return list(self.passive_words[:count])
        if address == 0x1187:
            return list(self.passive_words[2:8])[:count]
        return [0] * count

    def disconnect(self):
        pass


def run_job(tmp_path, plan_names, transport, *, interval_scale=1.0,
            steps=100, now=100.0, next_deadline_offset=10.0,
            mask_revalidate_s=None):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        job = DiagnosticsJob(
            load_diagnostic_catalogue(CANDIDATE8),
            plan_names=plan_names, interval_scale=interval_scale,
            mask_revalidate_s=mask_revalidate_s)
        for _ in range(steps):
            job.clock = lambda current=now: current
            job.step(DEVICE, transport, store,
                     next_deadline=now + next_deadline_offset)
            now += 0.05
        return store, job
    finally:
        if store.db is not None:
            store.close()


def test_candidate8_is_additive_candidate6_remains_immutable():
    c6 = load_auxiliary(CANDIDATE6)
    c8 = load_auxiliary(CANDIDATE8)
    assert c6.version == "0.5.0-candidate6" and len(c6.definitions) == 150
    assert c8.version == "0.7.0-candidate8"
    assert c8.definitions[:len(c6.definitions)] == c6.definitions
    new = {item.id: item for item in c8.definitions[len(c6.definitions):]}
    assert set(new) == {"remote3_mask", "passive_timeout",
                        "passive_timeout_action", "passive_manual_gdes",
                        "passive_battery_min", "passive_battery_max"}
    assert (new["remote3_mask"].address, new["remote3_mask"].count,
            new["remote3_mask"].data_type) == (0x1180, 4, "MASK64")
    assert (new["passive_timeout"].address, new["passive_timeout"].unit) == (0x1184, "s")
    assert (new["passive_timeout_action"].address,
            new["passive_timeout_action"].enum[0]) == (0x1185, "force_standby")
    for name, address in (("passive_manual_gdes", 0x1187),
                          ("passive_battery_min", 0x1189),
                          ("passive_battery_max", 0x118B)):
        definition = new[name]
        assert (definition.address, definition.count, definition.data_type,
                definition.unit, definition.word_order) == (
                    address, 2, "I32", "W", "high_first")
    assert load_diagnostic_catalogue(CANDIDATE6).version == "0.5.0-candidate6"
    assert load_diagnostic_catalogue(CANDIDATE8).version == "0.7.0-candidate8"


def test_control_plan_reviewed_intervals_cadences_and_history_fields():
    job = DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8))
    by_name = {plan.name: plan for plan in job.plans}
    expected = {
        "fault_status": (10.0, [(0x0405, 18), (0x0432, 12)]),
        "bms": (10.0, [(0x900E, 8), (0x9016, 2)]),
        "battery_limits": (5.0, [(0x0644, 2)]),
        "energy_storage_mode": (5.0, [(0x1110, 1)]),
        "passive_configuration": (10.0, [(0x1184, 2), (0x1187, 6)]),
        "battery_configured_limits": (3600.0, [(0x104B, 2)]),
    }
    for name, (interval, blocks) in expected.items():
        plan = by_name[name]
        assert plan.interval_s == interval
        assert [(block.address, block.count) for block in plan.blocks] == blocks
    # No legacy scheduler/selector addresses and no arbitrary expansion.
    all_addresses = [(block.address, block.count)
                     for plan in job.plans for block in plan.blocks]
    for address, count in all_addresses:
        assert not (0x118D <= address <= 0x11A9)
        assert not (0x1111 <= address <= 0x113F)
    assert not any(count > 62 for _, count in all_addresses)
    assert "diagnostics_passive_configuration" in CONTROL_HISTORY_FIELDS
    assert "passive_manual_gdes" in CONTROL_HISTORY_FIELDS[
        "diagnostics_passive_configuration"]
    # Legacy candidate6 history mapping remains unchanged.
    assert "passive_manual_gdes" not in HISTORY_FIELDS.get(
        "diagnostics_fault_status", ())
    assert HISTORY_FIELDS["diagnostics_bms"] == tuple(sorted({
        "bms_realtime_capacity", "bms_total_voltage", "bms_total_current",
        "bms_cell_average_temperature", "bms_soc", "bms_soh",
        "bms_protection_0", "bms_protection_1", "bms_version_stage",
        "bms_version_major", "bms_version_custom", "bms_version_minor"}))


def test_control_plan_mask_gating_and_periodic_revalidation(tmp_path):
    # A failed mask prevents the dependent request and records capability_unknown.
    transport = FakeControlTransport(fail_addresses=(0x1100,))
    store = Store(tmp_path / "evidence.sqlite")
    try:
        job = DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8),
                             plan_names=("energy_storage_mode",))
        job.clock = lambda: 100.0
        job.step(DEVICE, transport, store, next_deadline=110.0)
        assert transport.calls == [(0x1100, 4)]
        rows = store.db.execute(
            "SELECT outcome FROM auxiliary_blocks WHERE parameter_id='energy_storage_mode'"
        ).fetchall()
        assert rows and rows[0][0] == "capability_unknown"
    finally:
        store.close()

    # A mask without the target bit requests nothing and reports unsupported.
    transport = FakeControlTransport(mask_overrides={
        0x1100: mask_words(0x1100, [0x1100, 0x1101, 0x1102, 0x1103])})
    store = Store(tmp_path / "unsupported.sqlite")
    try:
        job = DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8),
                             plan_names=("energy_storage_mode",))
        job.clock = lambda: 100.0
        for _ in range(4):
            job.step(DEVICE, transport, store, next_deadline=110.0)
        assert (0x1110, 1) not in transport.calls
        row = store.db.execute(
            "SELECT outcome FROM auxiliary_blocks WHERE parameter_id='energy_storage_mode'"
        ).fetchone()
        assert row[0] == "unsupported_by_mask"
    finally:
        store.close()

    # Periodic revalidation re-reads the mask after TTL and defers the block to
    # the following cycle rather than performing two requests in one cycle.
    transport = FakeControlTransport()
    store = Store(tmp_path / "revalidate.sqlite")
    try:
        now = [100.0]
        job = DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8),
                             plan_names=("energy_storage_mode",),
                             mask_revalidate_s=1.0)
        job.clock = lambda: now[0]
        job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
        assert transport.calls == [(0x1100, 4)]
        now[0] += 0.1
        job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
        assert transport.calls[-1] == (0x1110, 1)
        # Next plan is due 5 s later; move past interval and mask TTL.
        now[0] += 6.0
        job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
        assert transport.calls[-1] == (0x1100, 4)
        count = len(transport.calls)
        now[0] += 0.1
        job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
        assert len(transport.calls) == count + 1
        assert transport.calls[-1] == (0x1110, 1)
    finally:
        store.close()


def test_interval_scale_preserves_freshness_awareness_for_slower_link(tmp_path):
    transport = FakeControlTransport()
    store = Store(tmp_path / "scaled.sqlite")
    try:
        now = [100.0]
        job = DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8),
                             plan_names=("energy_storage_mode",),
                             interval_scale=2.0)
        job.clock = lambda: now[0]
        job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
        now[0] += 0.1
        result = job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
        assert result is not None and result.outcome == "success"
        assert job.next_due["energy_storage_mode"] == pytest.approx(now[0] + 10.0)
    finally:
        store.close()
    with pytest.raises(ValueError):
        DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8), interval_scale=0.1)


def test_control_blocks_decode_signed_i32_and_bms_alarm_words(tmp_path):
    transport = FakeControlTransport(
        passive_words=[0, 0, 0xFFFF, 0xFF9C, 0, 100, 0xFFFF, 0xFF38],
        limit_words=[266, 1333], alarm_words=[0x1000, 0])
    store = Store(tmp_path / "decode.sqlite")
    try:
        now = [100.0]
        job = DiagnosticsJob(load_diagnostic_catalogue(CANDIDATE8),
                             plan_names=("passive_configuration",
                                         "battery_limits", "bms"))
        for _ in range(60):
            job.clock = lambda: now[0]
            job.step(DEVICE, transport, store, next_deadline=now[0] + 10)
            now[0] += 0.05
        values = {}
        for row in store.db.execute(
                "SELECT b.parameter_id,v.value_json FROM auxiliary_values v "
                "JOIN auxiliary_blocks b ON b.block_id=v.block_id"):
            values[row[0]] = json.loads(row[1])
        passive = values["passive_setpoints"]["fields"]
        assert passive["passive_manual_gdes"]["value"] == -100
        assert passive["passive_manual_gdes"]["raw_words"] == [0xFFFF, 0xFF9C]
        assert passive["passive_battery_min"]["value"] == 100
        assert passive["passive_battery_max"]["value"] == -200
        assert passive["passive_manual_gdes"]["sign_status"] == "unresolved"
        limits = values["battery_current_limits"]["fields"]
        assert limits["battery_charge_current_limit"]["value"] == 2.66
        assert limits["battery_discharge_current_limit"]["value"] == 13.33
        assert limits["battery_charge_current_limit"]["raw_words"] == [266]
        alarms = values["bms_alarms"]["fields"]["bms_alarms"]
        assert alarms["value"] == 0x10000000
        assert alarms["raw_words"] == [0x1000, 0]
        assert "dynamically authoritative" not in json.dumps(values).lower()
    finally:
        store.close()


def _essential_cycle(store, device, at):
    class EssentialFake(FakeControlTransport):
        def read_holding_registers(self, address, count):
            self.calls.append((address, count))
            if address == 0x0480:
                words = [0] * count
                words[:4] = [0xFFFF] * 4
                words[4] = 5000
                words[8] = 0
                return words
            if address == 0x0584:
                return [0] * count
            if address == 0x0604:
                return [4065, 100, 1333, 25, 55, 100]
            return super().read_holding_registers(address, count)
    device = replace(device, state_policy="disabled", dc_bus_policy="disabled")
    cycle_id, _blocks, _overrun = acquire_cycle(
        device, EssentialFake(), BASE, store)
    with store.db:
        store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                         (at.isoformat(), at.isoformat(), cycle_id))
        store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                         "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
        store.db.execute("UPDATE measurements SET request_started_at=?,response_received_at=? "
                         "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
    return cycle_id


def _add_aux(store, device, at, kind, blocks):
    snapshot = f"snap-{kind}-{at.timestamp()}"
    store.begin_auxiliary(snapshot, device.id, kind, at.isoformat(),
                          "sofar_g3_aux_122_research", "0.7.0-candidate8",
                          "ari-sofar-diagnostics/0.1.0", status="completed")
    for parameter_id, address, count, raw, value, outcome in blocks:
        block = BlockResult(parameter_id, address, count, at,
                            at if outcome == "success" else None, 5.0,
                            raw, outcome)
        bid = store.add_auxiliary_block(snapshot, parameter_id, block)
        if value is not None and outcome == "success":
            store.add_auxiliary_value(bid, value, "mixed", "test",
                                      "documented_unverified", "synthetic",
                                      "ari-sofar-diagnostics/0.1.0")
    store.finish_auxiliary(snapshot, at.isoformat(), status="completed")
    return snapshot


def _populate_control_evidence(production, device, at):
    store = Store(production)
    try:
        _essential_cycle(store, device, at)
        _add_aux(store, device, at, "diagnostics_energy_storage_mode", [
            ("remote_control_mask", 0x1100, 4, (15, 0xFFFF, 0xFFFF, 0xFFF),
             "0x000FFFFFFFFF0FFF", "success"),
            ("energy_storage_mode", 0x1110, 1, (0,), 0, "success"),
            ("remote3_mask", 0x1180, 4, (0, 1023, 0xFFFF, 0xFFFF),
             "0x000003FFFFFFFFFF", "success"),
        ])
        _add_aux(store, device, at, "diagnostics_battery_limits", [
            ("battery_current_limits", 0x0644, 2, (266, 1333), {
                "fields": {
                    "battery_charge_current_limit": {
                        "parameter_id": "battery_charge_current_limit",
                        "address": 0x0644, "raw_words": [266], "value": 2.66,
                        "unit": "A", "scale": 0.01, "data_type": "U16",
                        "semantic_status": "documented_unverified",
                        "sign_status": "not_applicable"},
                    "battery_discharge_current_limit": {
                        "parameter_id": "battery_discharge_current_limit",
                        "address": 0x0645, "raw_words": [1333], "value": 13.33,
                        "unit": "A", "scale": 0.01, "data_type": "U16",
                        "semantic_status": "documented_unverified",
                        "sign_status": "not_applicable"}}}, "success"),
        ])
        _add_aux(store, device, at, "diagnostics_battery_configured_limits", [
            ("battery_configured_limits", 0x104B, 2, (3500, 1400), {
                "fields": {
                    "battery_max_charge_current": {
                        "parameter_id": "battery_max_charge_current",
                        "address": 0x104B, "raw_words": [3500], "value": 35.0,
                        "unit": "A", "scale": 0.01, "data_type": "U16",
                        "semantic_status": "documented_unverified"},
                    "battery_max_discharge_current": {
                        "parameter_id": "battery_max_discharge_current",
                        "address": 0x104C, "raw_words": [1400], "value": 14.0,
                        "unit": "A", "scale": 0.01, "data_type": "U16",
                        "semantic_status": "documented_unverified"}}}, "success"),
        ])
        _add_aux(store, device, at, "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, (100, 4000, 10, 25, 55, 100, 0, 0x8000), {
                "fields": {
                    "bms_protection_0": {"raw_words": [0], "value": 0},
                    "bms_protection_1": {"raw_words": [0x8000], "value": 0x8000},
                }}, "success"),
            ("bms_alarms", 0x9016, 2, (0x1000, 0), {
                "fields": {"bms_alarms": {
                    "parameter_id": "bms_alarms", "address": 0x9016,
                    "raw_words": [0x1000, 0], "value": 0x10000000,
                    "unit": "bitmask", "scale": 1, "data_type": "U32",
                    "semantic_status": "documented_unverified"}}}, "success"),
        ])
        _add_aux(store, device, at, "diagnostics_passive_configuration", [
            ("passive_timeout_group", 0x1184, 2, (0, 0), {
                "fields": {
                    "passive_timeout": {"parameter_id": "passive_timeout",
                                        "address": 0x1184, "raw_words": [0],
                                        "value": 0, "unit": "s", "scale": 1,
                                        "data_type": "U16",
                                        "semantic_status": "documented_unverified"},
                    "passive_timeout_action": {
                        "parameter_id": "passive_timeout_action",
                        "address": 0x1185, "raw_words": [0], "value": 0,
                        "unit": "mode", "scale": 1, "data_type": "U16",
                        "semantic_status": "documented_unverified"}}}, "success"),
            ("passive_setpoints", 0x1187, 6, (0, 0, 0, 100, 0, 100), {
                "fields": {
                    "passive_manual_gdes": {
                        "parameter_id": "passive_manual_gdes", "address": 0x1187,
                        "raw_words": [0, 0], "value": 0, "unit": "W",
                        "scale": 1, "data_type": "I32",
                        "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_min": {
                        "parameter_id": "passive_battery_min", "address": 0x1189,
                        "raw_words": [0, 100], "value": 100, "unit": "W",
                        "scale": 1, "data_type": "I32",
                        "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_max": {
                        "parameter_id": "passive_battery_max", "address": 0x118B,
                        "raw_words": [0, 100], "value": 100, "unit": "W",
                        "scale": 1, "data_type": "I32",
                        "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"}}}, "success"),
        ])
        _add_aux(store, device, at, "diagnostics_fault_status", [
            ("realtime_sysinfo_mask", 0x0400, 4,
             (16383, 65473, 1409, 65535), "0x3FFFFFC10581FFFF", "success"),
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, {
                "faults": {"active": [], "unknown_active": [],
                           "read_word_count": 12}}, "success"),
            ("fault_words_19_30", 0x0432, 12, (0,) * 12, {
                "faults": {"active": [], "unknown_active": [],
                           "read_word_count": 12}}, "success"),
        ])
    finally:
        store.close()


def test_adapter_maps_pack_limits_configured_limits_bms_alarms_and_fault_coverage(tmp_path):
    production = tmp_path / "production.sqlite"
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    device = replace(DEVICE, id="inverter_home", model="HYD 10KTL-3PH",
                     firmware="V120005", address="SET_LOCALLY")
    _populate_control_evidence(production, device, now)
    adapter = ProductionMeasurementAdapter(EvidenceQueries(production))
    frame = adapter.frame_for_device(
        device, now=(now + timedelta(seconds=2)).isoformat(),
        validation_options={"freshness_policy": DEFAULT_FRESHNESS_POLICY})
    assert frame.usable_value("battery_charge_limit_a") == 2.66
    assert frame.usable_value("battery_discharge_limit_a") == 13.33
    assert frame.usable_value("battery_configured_charge_limit_a") == 35.0
    assert frame.usable_value("battery_configured_discharge_limit_a") == 14.0
    assert frame.measurements["battery_charge_limit_a"].provenance["record"]["raw_words"] == [266]
    # BMS alarm/protection raw words and unresolved bit 28 are preserved, never defined.
    alarm = frame.measurements["bms_alarm_raw"].value
    assert alarm["alarm_words"]["bms_alarms"] == [0x1000, 0]
    assert alarm["protection_words"]["bms_protection_1"] == [0x8000]
    assert any(bit["u32_bit"] == 28 and bit["meaning_status"] == "unresolved"
               for bit in alarm["alarm_bits"])
    assert alarm["bit_meanings_status"] == "unresolved"
    assert alarm["sources_complete"] is True
    # Mask-known incomplete fault coverage is preserved and never fault-free.
    faults = frame.measurements["fault_indicators"].value
    assert faults["read_word_count"] == 24
    assert faults["coverage_complete"] is False
    assert faults["mask_evidence"]["unsupported_fault_words"] == [
        f"0x{address:04X}" for address in range(0x0411, 0x0417)]
    assert classify_fault_status(frame, DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time))["status"] == "unknown_fault_status"
    assert classify_bms_alarm_status(frame, DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time))["status"] == "unknown"
    # Current limits are visible, but dynamic BMS authority remains unverified.
    bms = evaluate_bms(frame, DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time))
    assert bms["current_limits"]["charge"]["value_a"] == 2.66
    assert bms["charge_limit"]["status"] == "candidate_unverified"
    candidate = bms["charge_limit"]["derived_candidate"]
    assert candidate["raw_product_w"] == pytest.approx(406.5 * 2.66, rel=1e-6)
    assert candidate["unmodified_power_limit_w"] == candidate["raw_product_w"]
    assert candidate["derated_power_limit_w"] == candidate["conservative_power_limit_w"]
    assert candidate["conservative_power_limit_w"] == pytest.approx(
        406.5 * 2.66 * 0.9, rel=1e-6)
    assert candidate["safety_factor"] == 0.9
    assert candidate["validation_status"] == "derived_candidate_semantics_unverified"
    assert candidate["usable_for_control"] is False
    assert candidate["semantics_verified"] is False
    assert candidate["voltage_boundary_verified"] is False
    assert candidate["units_verified"] is False
    assert candidate["timestamp_skew_s"] == pytest.approx(0.0, abs=0.01)
    assert bms["charge_limit"]["usable_for_control"] is False


def test_capability_evidence_freshness_and_configuration_readback(tmp_path):
    production = tmp_path / "production.sqlite"
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    device = replace(DEVICE, id="inverter_home", model="HYD 10KTL-3PH",
                     firmware="V120005", address="SET_LOCALLY")
    _populate_control_evidence(production, device, now)
    evidence = read_persisted_control_evidence(production, device.id)
    config = evidence["configuration_readback"]
    assert config["energy_management_mode"]["value"] == 0
    assert config["passive_timeout"]["value"] == 0
    assert config["passive_timeout_action"]["value"] == 0
    assert config["passive_manual_gdes"]["value"] == 0
    assert config["passive_manual_gdes"]["raw_words"] == [0, 0]
    assert config["passive_battery_min"]["value"] == 100
    assert config["passive_battery_max"]["value"] == 100
    assert config["configured_battery_charge_limit"]["value"] == 35.0
    assert config["configured_battery_discharge_limit"]["value"] == 14.0
    provenance = evidence["capability_evidence"]["provenance"]
    assert provenance["remote_control_mask"]["observed_at"] == now.isoformat()
    assert provenance["remote3_mask"]["raw_words"] == [0, 1023, 65535, 65535]

    adapter = ProductionMeasurementAdapter(EvidenceQueries(production))
    frame = adapter.frame_for_device(
        device, now=(now + timedelta(seconds=2)).isoformat(),
        validation_options={"freshness_policy": DEFAULT_FRESHNESS_POLICY})
    report = evaluate_control_readiness(
        frame, device=device, transport="remote_rtu", firmware="V120005",
        capability_evidence=evidence["capability_evidence"],
        configuration_readback=config,
        ownership_status="monitoring_acquisition_active")
    data = report.to_dict()
    assert data["physical_control_locked"] is True
    assert data["operating_mode"]["value"] == 0
    assert data["operating_mode"]["freshness"] == "control_usable"
    assert data["register_capability_evidence"]["remote1_mask"]["freshness"] == "control_usable"
    assert data["register_capability_evidence"]["remote3_mask"]["freshness"] == "control_usable"
    assert data["watchdog"]["configuration"]["passive_timeout"]["value"] == 0
    assert data["configuration_readback"]["passive_manual_gdes"]["value"] == 0
    assert data["bms"]["current_limits"]["discharge"]["value_a"] == 13.33
    assert data["dynamic_power_limits"]["charge"]["usable_for_control"] is False
    assert data["overall_status"] != "READY"

    # A stale capability mask blocks readiness explicitly while preserving words.
    old = now - timedelta(seconds=601)
    stale_provenance = {
        **provenance,
        "remote_control_mask": {**provenance["remote_control_mask"],
                                "observed_at": old.isoformat()},
    }
    stale_caps = {**evidence["capability_evidence"],
                  "provenance": stale_provenance}
    stale_report = evaluate_control_readiness(
        frame, device=device, transport="remote_rtu", firmware="V120005",
        capability_evidence=stale_caps,
        configuration_readback=config,
        ownership_status="monitoring_acquisition_active")
    codes = {blocker.code for blocker in stale_report.blockers}
    assert "remote1_mask_stale" in codes
    assert stale_report.register_capability_evidence["remote1_mask"]["self_bits_valid"]


def test_control_readiness_api_get_only_device_separated_and_read_only(tmp_path):
    production = tmp_path / "production.sqlite"
    now = datetime.now(timezone.utc)
    home = replace(DEVICE, id="inverter_home", model="HYD 10KTL-3PH",
                   firmware="V120005", address="SET_LOCALLY")
    lab = replace(DEVICE, id="inverter_lab", model="HYD 8KTL-3PH",
                  firmware="V112351", address="SET_LOCALLY")
    _populate_control_evidence(production, home, now)
    lab_store = Store(production)
    try:
        _essential_cycle(lab_store, lab, now)
    finally:
        lab_store.close()
    before_size = production.stat().st_size
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"), (home, lab))
    app = create_app(settings, {home.id: BASE, lab.id: BASE}, str(production),
                     start_workers=False)

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get(
                f"/api/v1/ems/devices/{home.id}/control-readiness")
            assert response.status == 200
            home_data = await response.json()
            assert home_data["contract"] == "ems_control_readiness_v1"
            assert home_data["physical_control_locked"] is True
            assert home_data["physical_write_authorized"] is False
            assert home_data["configuration_readback_evidence"]["passive_manual_gdes"]["value"] == 0
            assert home_data["bms"]["current_limits"]["charge"]["value_a"] == 2.66
            assert home_data["measurement_freshness"]["energy_management_mode"][
                "classification"] == "control_usable"
            lab_response = await client.get(
                f"/api/v1/control/readiness/{lab.id}")
            assert lab_response.status == 200
            lab_data = await lab_response.json()
            assert lab_data["device_id"] == lab.id
            assert lab_data["operating_mode"]["value"] is None
            assert lab_data["configuration_readback_evidence"] == {}
            assert "energy_management_mode" not in [
                name for name, item in lab_data["measurement_freshness"].items()
                if item.get("classification") == "control_usable"]
            for path in (
                    f"/api/v1/ems/devices/{home.id}/control-readiness",
                    f"/api/v1/control/readiness/{home.id}"):
                assert (await client.post(path)).status == 405
                assert (await client.put(path)).status == 405
                assert (await client.delete(path)).status == 405
            assert (await client.get(
                "/api/v1/control/readiness/unknown")).status == 404
            assert (await client.post("/api/v1/control/write")).status == 404
            assert (await client.post(
                f"/api/v1/ems/devices/{home.id}/control-write")).status == 404
        finally:
            await client.close()

    asyncio.run(scenario())
    # Read-only endpoints never write to the production database.
    assert production.stat().st_size == before_size


def test_derived_limit_never_substitutes_nominal_and_requires_contemporaneous_inputs():
    candidate = derive_battery_power_limit(
        10.0, 400.0, current_observed_at="2026-12-16T12:00:00+00:00",
        voltage_observed_at="2026-12-16T12:00:00+00:00",
        reference_time="2026-12-16T12:00:02+00:00")
    assert candidate["raw_product_w"] == 4000.0
    assert candidate["conservative_power_limit_w"] == 3600.0
    assert candidate["validation_status"] == "derived_candidate_semantics_unverified"
    assert candidate["usable_for_control"] is False
    stale = derive_battery_power_limit(
        10.0, 400.0, current_observed_at="2026-12-16T11:59:00+00:00",
        voltage_observed_at="2026-12-16T12:00:00+00:00",
        reference_time="2026-12-16T12:00:02+00:00")
    assert stale["validation_status"] == "timestamps_not_contemporaneous"
    assert stale["usable_for_control"] is False
    verified = derive_battery_power_limit(
        10.0, 400.0, current_observed_at="2026-12-16T12:00:00+00:00",
        voltage_observed_at="2026-12-16T12:00:00+00:00",
        reference_time="2026-12-16T12:00:02+00:00",
        semantics_verified=True, voltage_boundary_verified=True,
        units_verified=True)
    assert verified["validation_status"] == "verified_derived_candidate"
    assert verified["usable_for_control"] is True


def test_gateway_read_allowlist_validation_is_exact_and_rejects_writes(tmp_path):
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    config_path = tmp_path / "gateway.toml"
    intervals = [
        (1, 0x0400, 4), (1, 0x0405, 18), (1, 0x0432, 12),
        (1, 0x0640, 4), (1, 0x0644, 2), (1, 0x9000, 4),
        (1, 0x900E, 8), (1, 0x9016, 2), (1, 0x1040, 4),
        (1, 0x104B, 2), (1, 0x1100, 4), (1, 0x1110, 1),
        (1, 0x1180, 4), (1, 0x1184, 2), (1, 0x1187, 6),
    ]
    lines = [
        "[server]", 'bind_address = "127.0.0.1"', "port = 8080",
        'protocol = "ari-rtu-gateway/1"', f'token_file = "{token}"',
        'allowed_clients = ["127.0.0.1/32", "::1/128"]',
        "[channels.inverter_1]", 'serial_path = "/dev/serial/by-id/test"',
        "slave_id = 1",
    ]
    for slave, address, quantity in intervals:
        lines += ["[[channels.inverter_1.allowlist]]",
                  f"slave_id = {slave}", f"address = {address}",
                  f"quantity = {quantity}"]
    config_path.write_text("\n".join(lines) + "\n")
    config = load_gateway_config(config_path)
    channel = config.channels["inverter_1"]
    for _slave, address, quantity in intervals:
        assert channel.allows_register_read(1, address, quantity)
    assert not channel.allows_register_read(1, 0x1104, 1)
    assert not channel.allows_register_read(1, 0x118D, 2)
    assert not channel.allows_register_read(0, 0x1100, 4)
    assert not channel.allows_register_read(1, 0x1100, 5)
    # Unknown write-like configuration fields are rejected.
    bad = tmp_path / "bad.toml"
    bad.write_text(config_path.read_text().replace(
        "slave_id = 1", "slave_id = 1\nwrite_endpoint = true", 1))
    with pytest.raises(GatewayConfigurationError):
        load_gateway_config(bad)


def test_no_physical_write_endpoint_or_command_executor_is_added():
    routes = (ROOT / "src/ari_sofar/web/routes.py").read_text()
    control_api = (ROOT / "src/ari_sofar/control/api.py").read_text()
    control_init = (ROOT / "src/ari_sofar/control/__init__.py").read_text()
    for text in (routes, control_api):
        assert "write-holding" not in text
        assert "write_holding" not in text
        assert "/write" not in text
    assert "register_control_routes" in control_api
    assert "add_get" in control_api
    # Interactive control routes are exact preparation/review endpoints, never
    # a generic write or arbitrary register endpoint.
    for path in ("/control/session", "/control/propose", "/control/review",
                 "/control/apply", "/control/restore",
                 "/control/session/end"):
        assert path in control_api
    assert "/write" not in control_api
    assert "write_holding" not in control_api
    assert "add_put" not in control_api
    assert "SimulatedControlSession" in control_init
    assert "write_holding" not in control_init


def test_candidate9_extended_passive_scheduling_read_only_acquisition(tmp_path):
    from ari_sofar.diagnostics import EXTENDED_SCHEDULING_CATALOGUE_VERSION
    candidate9 = ROOT / "registers/sofar_g3_aux_122_candidate9.toml"
    c8 = load_auxiliary(CANDIDATE8)
    c9 = load_diagnostic_catalogue(candidate9)
    assert c9.version == EXTENDED_SCHEDULING_CATALOGUE_VERSION
    assert c9.definitions[:len(c8.definitions)] == c8.definitions
    new = {item.id: item for item in c9.definitions[len(c8.definitions):]}
    assert set(new) == {"passive_allowed_feed_in",
                        "passive_allowed_grid_import"}
    for definition_id, address in (
            ("passive_allowed_feed_in", 0x118D),
            ("passive_allowed_grid_import", 0x118F)):
        definition = new[definition_id]
        assert (definition.address, definition.count, definition.data_type,
                definition.unit, definition.word_order) == (
                    address, 2, "I32", "W", "high_first")
    job = DiagnosticsJob(c9)
    plan = next(p for p in job.plans if p.name == "passive_scheduling")
    assert plan.interval_s == 10.0
    assert [(block.address, block.count)
            for block in plan.blocks] == [
                (0x1187, 10), (0x118D, 2), (0x118F, 2)]
    assert "passive_allowed_feed_in" in CONTROL_HISTORY_FIELDS[
        "diagnostics_passive_scheduling"]
    assert "passive_allowed_grid_import" in CONTROL_HISTORY_FIELDS[
        "diagnostics_passive_scheduling"]

    class SchedulingTransport(FakeControlTransport):
        def __init__(self):
            super().__init__()
            self.scheduling_words = [0, 0, 0xFFFF, 0xFF9C, 0, 100,
                                     0xFFFF, 0xFF9C, 0, 200]

        def read_holding_registers(self, address, count):
            if address == 0x1187 and count == 10:
                self.calls.append((address, count))
                return list(self.scheduling_words)
            if address == 0x118D and count == 2:
                self.calls.append((address, count))
                return [0xFFFF, 0xFF9C]
            if address == 0x118F and count == 2:
                self.calls.append((address, count))
                return [0, 200]
            return super().read_holding_registers(address, count)

    transport = SchedulingTransport()
    store = Store(tmp_path / "candidate9.sqlite")
    try:
        now = [100.0]
        job = DiagnosticsJob(c9, plan_names=("passive_scheduling",),
                             mask_revalidate_s=600.0)
        for _ in range(120):
            job.clock = lambda current=now[0]: current
            job.step(DEVICE, transport, store,
                     next_deadline=now[0] + 10.0)
            now[0] += 0.05
        calls = transport.calls
        assert (0x1187, 10) in calls
        assert (0x118D, 2) in calls
        assert (0x118F, 2) in calls
        values = {}
        for row in store.db.execute(
                "SELECT b.parameter_id,v.value_json FROM auxiliary_values v "
                "JOIN auxiliary_blocks b ON b.block_id=v.block_id"):
            values[row[0]] = json.loads(row[1])
        block = values["passive_scheduling_block"]["fields"]
        assert block["passive_manual_gdes"]["value"] == 0
        assert block["passive_battery_min"]["value"] == -100
        assert block["passive_battery_max"]["value"] == 100
        assert block["passive_allowed_feed_in"]["raw_words"] == [0xFFFF, 0xFF9C]
        assert block["passive_allowed_feed_in"]["value"] == -100
        assert block["passive_allowed_grid_import"]["raw_words"] == [0, 200]
        assert block["passive_allowed_grid_import"]["value"] == 200
        feed = values["passive_allowed_feed_in"]["fields"][
            "passive_allowed_feed_in"]
        assert feed["raw_words"] == [0xFFFF, 0xFF9C]
        assert feed["value"] == -100
        assert feed["sign_status"] == "unresolved"
    finally:
        store.close()


def test_candidate10_remote_on_off_read_only_acquisition(tmp_path):
    from ari_sofar.diagnostics import REMOTE_ON_OFF_CATALOGUE_VERSION
    candidate9 = ROOT / "registers/sofar_g3_aux_122_candidate9.toml"
    candidate10 = ROOT / "registers/sofar_g3_aux_122_candidate10.toml"
    c9 = load_auxiliary(candidate9)
    c10 = load_diagnostic_catalogue(candidate10)
    assert c10.version == REMOTE_ON_OFF_CATALOGUE_VERSION
    assert c10.definitions[:len(c9.definitions)] == c9.definitions
    new = {item.id: item for item in c10.definitions[len(c9.definitions):]}
    assert set(new) == {"remote_on_off_control"}
    definition = new["remote_on_off_control"]
    assert (definition.address, definition.count, definition.data_type,
            definition.unit, definition.scale) == (0x1104, 1, "U16", "mode", 1)
    assert definition.enum == {0: "power_off", 1: "power_on"}
    job = DiagnosticsJob(c10)
    plan = next(p for p in job.plans if p.name == "remote_on_off")
    assert plan.interval_s == 10.0
    assert [(block.address, block.count, block.single)
            for block in plan.blocks] == [(0x1104, 1, True)]
    assert "remote_on_off_control" in CONTROL_HISTORY_FIELDS[
        "diagnostics_remote_on_off"]
    from ari_sofar.control.interactive import COMMAND_PREFLIGHT_ACQUISITION
    assert "remote_on_off" in COMMAND_PREFLIGHT_ACQUISITION[
        0x1104]["diagnostics_plans"]

    class RemoteOnOffTransport(FakeControlTransport):
        def read_holding_registers(self, address, count):
            if address == 0x1104 and count == 1:
                self.calls.append((address, count))
                return [1]
            return super().read_holding_registers(address, count)

    transport = RemoteOnOffTransport()
    store = Store(tmp_path / "candidate10.sqlite")
    try:
        now = 100.0
        job = DiagnosticsJob(c10, plan_names=("remote_on_off",),
                             mask_revalidate_s=600.0)
        for _ in range(40):
            job.clock = lambda current=now: current
            job.step(DEVICE, transport, store,
                     next_deadline=now + 10.0)
            now += 0.05
        assert transport.calls[:2] == [(0x1100, 4), (0x1104, 1)]
        row = store.db.execute(
            """SELECT b.parameter_id,b.raw_words_json,v.value_json
               FROM auxiliary_blocks b JOIN auxiliary_values v
                 ON v.block_id=b.block_id
               WHERE b.parameter_id='remote_on_off_control'""").fetchone()
        assert row is not None
        assert row[0] == "remote_on_off_control"
        assert json.loads(row[1]) == [1]
        assert json.loads(row[2]) == 1
    finally:
        store.close()


def test_candidate11_tou_timed_peak_read_only_plan_mask_gating_and_candidates(tmp_path):
    candidate10 = ROOT / "registers/sofar_g3_aux_122_candidate10.toml"
    candidate11 = ROOT / "registers/sofar_g3_aux_122_candidate11.toml"
    c10 = load_diagnostic_catalogue(candidate10)
    c11 = load_diagnostic_catalogue(candidate11)
    assert c11.version == "0.10.0-candidate11"
    assert c11.definitions[:len(c10.definitions)] == c10.definitions
    new = {item.id: item for item in c11.definitions[len(c10.definitions):]}
    assert len(new) == 33
    assert new["tou_timed_selector"].address == 0x1111
    assert new["timed_control_enable"].enum[0] == "disabled"
    assert new["peak_shaving_max_import_power_w"].data_type == "U32"
    job = DiagnosticsJob(c11, plan_names=("tou_timed_peak",))
    plan = next(item for item in job.plans if item.name == "tou_timed_peak")
    assert plan.interval_s == 21600.0
    assert [(block.name, block.address, block.count)
            for block in plan.blocks] == [
        ("tou_timed_selector", 0x1111, 1),
        ("timed_control_enable", 0x1112, 1),
        ("timed_tou_rule_block", 0x1113, 13),
        ("tou_rule_block", 0x1120, 16),
        ("peak_shaving_thresholds", 0x1130, 4),
    ]
    assert all(block.mask_address == 0x1100 for block in plan.blocks)
    assert not any(0x1134 <= block.address <= 0x113F
                   for block in plan.blocks)
    all_plans = DiagnosticsJob(c11).plans
    names = [item.name for item in all_plans]
    assert names[0] == "tou_timed_peak"
    assert [item.name for item in all_plans if item.name != "tou_timed_peak"] == [
        item.name for item in DiagnosticsJob(c10).plans]
    assert "tou_timed_selector" in CONTROL_HISTORY_FIELDS[
        "diagnostics_tou_timed_peak"]

    class TouTransport(FakeControlTransport):
        def read_holding_registers(self, address, count):
            if address == 0x1111:
                self.calls.append((address, count))
                return [0][:count]
            if address == 0x1112:
                self.calls.append((address, count))
                return [0][:count]
            if address == 0x1113 and count == 13:
                self.calls.append((address, count))
                return [0x1600, 0x051E, 0x0600, 0x1500, 0, 1000, 0, 1000,
                        0, 0, 0, 0, 0]
            if address == 0x1120 and count == 16:
                self.calls.append((address, count))
                return [0, 1, 0, 0x173B, 0x0014, 0, 1000, 0x0101, 0x0C1F,
                        0x007F, 0, 0, 0, 0, 0, 0]
            if address == 0x1130 and count == 4:
                self.calls.append((address, count))
                return [0, 0, 0, 0]
            return super().read_holding_registers(address, count)

    transport = TouTransport()
    store = Store(tmp_path / "candidate11.sqlite")
    try:
        now = 100.0
        job = DiagnosticsJob(c11, plan_names=("tou_timed_peak",),
                             mask_revalidate_s=600.0)
        for _ in range(30):
            job.clock = lambda current=now: current
            job.step(DEVICE, transport, store,
                     next_deadline=now + 10.0)
            now += 0.05
        assert transport.calls[:2] == [(0x1100, 4), (0x1111, 1)]
        assert (0x1134, 1) not in transport.calls
        values = {}
        for row in store.db.execute(
                """SELECT b.parameter_id,b.raw_words_json,v.value_json
                   FROM auxiliary_blocks b JOIN auxiliary_values v
                     ON v.block_id=b.block_id
                   WHERE b.parameter_id LIKE 'tou_%'
                      OR b.parameter_id IN ('timed_control_enable',
                        'timed_tou_rule_block','peak_shaving_thresholds')"""):
            values[row[0]] = (json.loads(row[1]), json.loads(row[2]))
        assert values["timed_control_enable"][0] == [0]
        assert values["timed_control_enable"][1][
            "candidate_decoding"]["fields"][0]["candidate"] == "disabled"
        assert values["tou_timed_selector"][1][
            "candidate_decoding"]["fields"][0]["candidate"] == (
                "selector/raw index 0")
        timed = {
            field["address_hex"]: field
            for field in values["timed_tou_rule_block"][1][
                "candidate_decoding"]["fields"]}
        assert timed["0x1113"]["candidate"].startswith("22:00")
        assert timed["0x1114"]["candidate"].startswith("05:30")
        assert "1000" in timed["0x1117"]["candidate"]
        assert "1000" in timed["0x1119"]["candidate"]
        tou = {
            field["address_hex"]: field
            for field in values["tou_rule_block"][1][
                "candidate_decoding"]["fields"]}
        assert tou["0x1123"]["candidate"].startswith("23:59")
        assert "20 %" == tou["0x1124"]["candidate"]
        assert "1000" in tou["0x1125"]["candidate"]
        assert tou["0x1127"]["candidate"].startswith("01/01")
        assert tou["0x1128"]["candidate"].startswith("12/31")
        assert "all 7 weekday bits" in tou["0x1129"]["candidate"]
        assert "bit0 clear" in tou["0x112B"]["candidate"]
        peak = (values["peak_shaving_thresholds"][1]["candidate_decoding"]
                ["fields"])
        assert all("outside documented active range" in field["candidate"]
                   for field in peak)
    finally:
        store.close()

    # Reconcile Labor's persisted-ledger arrays directly against the decoder.
    labor_words = {
        "tou_timed_selector": [0],
        "timed_control_enable": [0],
        "timed_tou_rule_block": [0x1600, 0x051E, 0x0600, 0x1500, 0, 1000,
                                 0, 1000, 0, 0, 0, 0, 0],
        "tou_rule_block": [0, 0, 0, 0, 0, 0, 0, 0x0100, 0x0100, 0, 0, 0,
                           0, 0, 0, 0],
        "peak_shaving_thresholds": [0, 0, 0, 0],
    }
    for block in plan.blocks:
        payload = decode_diagnostic_block(
            block, {item.id: item for item in c11.definitions},
            labor_words[block.name])
        decoded = {field["address_hex"]: field
                   for field in payload["candidate_decoding"]["fields"]}
        if block.name == "timed_tou_rule_block":
            assert decoded["0x1113"]["candidate"].startswith("22:00")
            assert decoded["0x1117"]["candidate"].endswith("= 1000")
        if block.name == "tou_rule_block":
            assert "ambiguous" in decoded["0x1123"]["candidate"]
            assert "00:00 (packed bytes" not in decoded["0x1123"]["candidate"]
            assert "zero/unset" in decoded["0x1124"]["candidate"]
            assert decoded["0x1127"]["hex"] == "0x0100"
            assert decoded["0x1128"]["hex"] == "0x0100"
            assert "month=1, day=0" in decoded["0x1127"]["candidate"]
            assert decoded["0x1129"]["candidate"] == "no weekday bits set (0x0000)"

    # Mask gating: clear the 0x1120-0x112F bits; no request may be sent there.
    class UnsupportedMaskTransport(FakeControlTransport):
        pass

    supported = (list(range(0x1100, 0x110C)) +
                 list(range(0x1110, 0x1120)) +
                 list(range(0x1130, 0x1134)))
    transport2 = UnsupportedMaskTransport(mask_overrides={
        0x1100: mask_words(0x1100, supported)})
    transport2.read_holding_registers = (
        lambda address, count: _tou_mask_gated_read(transport2, address, count))
    store2 = Store(tmp_path / "candidate11-mask.sqlite")
    try:
        now = 100.0
        job = DiagnosticsJob(c11, plan_names=("tou_timed_peak",),
                             mask_revalidate_s=600.0)
        for _ in range(30):
            job.clock = lambda current=now: current
            job.step(DEVICE, transport2, store2,
                     next_deadline=now + 10.0)
            now += 0.05
        assert (0x1100, 4) in transport2.calls
        assert (0x1120, 16) not in transport2.calls
        rows = store2.db.execute(
            """SELECT parameter_id,outcome FROM auxiliary_blocks
               WHERE parameter_id='tou_rule_block'""").fetchall()
        assert rows and rows[0][0] == "tou_rule_block"
        assert rows[0][1] == "unsupported_by_mask"
    finally:
        store2.close()


def _tou_mask_gated_read(transport, address, count):
    transport.calls.append((address, count))
    if address == 0x1100:
        return list(transport._mask(0x1100))
    return [0] * count


def test_priority_refresh_block_filter_reads_only_reviewed_requested_blocks(tmp_path):
    candidate9 = ROOT / "registers/sofar_g3_aux_122_candidate9.toml"
    catalogue = load_diagnostic_catalogue(candidate9)

    class FilterTransport(FakeControlTransport):
        def read_holding_registers(self, address, count):
            if address == 0x1187 and count == 10:
                self.calls.append((address, count))
                return [0, 0, 0, 100, 0, 200, 0, 0, 0, 0]
            return super().read_holding_registers(address, count)

    transport = FilterTransport()
    store = Store(tmp_path / "block-filter.sqlite")
    try:
        now = 100.0
        job = DiagnosticsJob(
            catalogue,
            plan_names=("fault_status", "bms", "energy_storage_mode",
                        "passive_configuration", "passive_scheduling"),
            mask_revalidate_s=600.0)
        job.request_priority_refresh(
            ("passive_scheduling",), generation=7,
            block_names={"passive_scheduling": ("passive_scheduling_block",)})
        for _ in range(20):
            job.clock = lambda current=now: current
            job.step(DEVICE, transport, store,
                     next_deadline=now + 10.0)
            now += 0.05
        assert job.priority_pending_names() == []
        assert (0x1187, 10) in transport.calls
        assert (0x118D, 2) not in transport.calls
        assert (0x118F, 2) not in transport.calls
        job.clear_priority_refresh()
        assert job.priority_blocks == {}
    finally:
        store.close()
