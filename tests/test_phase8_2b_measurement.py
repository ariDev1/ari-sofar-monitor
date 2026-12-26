"""Phase 8.2B WP-03 measurement integrity tests (MI-01/03/04/05/07/08).

Purely synthetic/offline fixtures: temporary databases, fake transports and
in-memory snapshots. No serial port, gateway, inverter, production database,
service, network request or physical write is used.
"""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

import pytest

from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.auxiliary_probe import bounded_investigation
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device, get_device, load_settings
from ari_sofar.diagnostics import DiagnosticsJob, decode_diagnostic_block
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.measurements import BlockResult
from ari_sofar.metadata_discovery import IDENTITY_READS, MetadataDiscovery
from ari_sofar.storage import Store
from ari_sofar.transport.errors import TransportConnectionLostError
from ari_sofar.web.queries import EvidenceQueries
from ari_sofar.web.snapshot_views import _projected_unit, snapshot_to_latest

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner, _seed_known_pcu_identities,
    _write_local_config,
)
from test_extended_diagnostics import (
    DEVICE as DIAG_DEVICE, FakeTransport as DiagnosticFakeTransport,
    diagnostic_catalogue, run_plan,
)
from test_auxiliary import CATALOGUE as AUX_CATALOGUE
from test_metadata_discovery import (
    BmsFake, CAT as META_CAT, DEVICE as META_DEVICE, Fake as MetaFake,
    run_steps,
)


V06 = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")


def _snapshot_device(tmp_path: Path) -> Device:
    return Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082,
        token_file=str(tmp_path / "api.token"), use_tls=False,
        enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", poll_interval=1.0)


def _mask_for(base: int, addresses=()) -> list[int]:
    # Always include the mask's own four self-bits (base+0..base+3).
    wanted = set(addresses) | set(range(base, base + 4))
    value = 0
    for address in wanted:
        if base <= address < base + 64:
            value |= 1 << (address - base)
    return [(value >> shift) & 0xFFFF for shift in (48, 32, 16, 0)]


def _self_bits_only(base: int) -> list[int]:
    return _mask_for(base)


class MaskTransport(FakeReadTransport):
    """FakeReadTransport with explicit mask words and per-address responses."""

    def __init__(self, *, mask_overrides=None, responses=None,
                 fail_addresses=None, connection_lost_once=None,
                 selector_sequence=None, **kwargs):
        super().__init__(**kwargs)
        self.mask_overrides = dict(mask_overrides or {})
        self.responses = dict(responses or {})
        self.fail_addresses = set(fail_addresses or ())
        self.connection_lost_once = connection_lost_once
        self.selector_sequence = (list(selector_sequence)
                                  if selector_sequence is not None else None)
        self._selector_reads = 0
        for base, words in self.mask_overrides.items():
            if isinstance(words, (list, tuple)) and len(words) == 4:
                for index, word in enumerate(words):
                    self.words[base + index] = word

    def read_holding_registers(self, address, quantity):
        if self.connection_lost_once is not None and \
                address == self.connection_lost_once:
            self.connection_lost_once = None
            self.calls.append((address, quantity))
            raise TransportConnectionLostError("synthetic connection lost")
        if address in self.fail_addresses:
            self.calls.append((address, quantity))
            raise TimeoutError("synthetic mask timeout")
        if address == 0x6044 and self.selector_sequence is not None:
            self.calls.append((address, quantity))
            index = min(self._selector_reads, len(self.selector_sequence) - 1)
            self._selector_reads += 1
            return [self.selector_sequence[index]]
        if address in self.responses:
            self.calls.append((address, quantity))
            response = self.responses[address]
            return (list(response) if isinstance(response, (list, tuple))
                    else [response] * quantity)
        if address in self.mask_overrides:
            self.calls.append((address, quantity))
            return list(self.mask_overrides[address])
        return super().read_holding_registers(address, quantity)


# -- MI-01 capability-mask enforcement in the local owner --------------------

def test_mi01_supported_masks_gate_all_local_blocks_and_masks_precede_reads(
        tmp_path):
    transport = MaskTransport()
    owner, _clock = _owner(
        tmp_path, transport, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        for name, mask_name in (
                ("load_total", "load_mask"), ("load_l1", "load_mask"),
                ("state", "realtime_sysinfo_mask"),
                ("dc_bus_voltage", "internal_measurement_mask"),
                ("energy_storage_mode", "remote_control_mask"),
                ("passive_timeout_action", "remote3_mask"),
                ("passive_schedule", "remote3_mask"),
                ("fault_words_1_18", "realtime_sysinfo_mask"),
                ("fault_words_19_30", "realtime_sysinfo_mask"),
                ("bms_realtime", "bms_system_mask"),
                ("bms_alarms", "bms_system_mask"),
                ("bms_version", "bms_system_mask"),
                ("battery_current_limits", "battery_totals_mask")):
            block = snapshot["blocks"][name]
            assert block["outcome"] == "success", (name, block)
            assert block["fresh"] is True, name
            assert block["capability_status"] == "supported", name
            assert block["capability_mask"]["name"] == mask_name
            assert block["capability_mask"]["self_bits_valid"] is True
        addresses = [address for address, _count in transport.calls]
        for mask_base in (0x0500, 0x06C0, 0x0400, 0x0640, 0x9000,
                          0x1100, 0x1180):
            assert mask_base in addresses
        assert addresses.index(0x0500) < addresses.index(0x0504)
        assert addresses.index(0x06C0) < addresses.index(0x06CC)
        for mask_base, gated in ((0x0400, 0x0404), (0x0400, 0x0405),
                                 (0x0640, 0x0644),
                                 (0x9000, 0x900E), (0x1100, 0x1110),
                                 (0x1180, 0x1184), (0x1180, 0x1187)):
            assert addresses.index(mask_base) < addresses.index(gated)
        # The MODBUS request plan still has the reviewed masks only.
        assert transport.calls[:3] == [(0x0480, 62), (0x0584, 6), (0x0604, 6)]
    finally:
        owner.close()


def test_mi01_unsupported_invalid_and_missing_masks_never_request_gated(tmp_path):
    # Valid self-bits only: every target bit is clear.
    masks = {base: _self_bits_only(base)
             for base in (0x0500, 0x06C0, 0x0400, 0x0640, 0x9000,
                          0x1100, 0x1180)}
    transport = MaskTransport(mask_overrides=masks)
    (tmp_path / "unsupported").mkdir()
    owner, _clock = _owner(
        tmp_path / "unsupported", transport,
        max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        gated = {
            "state": 0x0404,
            "load_total": 0x0504, "load_l1": 0x050C,
            "dc_bus_voltage": 0x06CC,
            "energy_storage_mode": 0x1110,
            "passive_timeout_action": 0x1184,
            "passive_schedule": 0x1187,
            "fault_words_1_18": 0x0405,
            "fault_words_19_30": 0x0432,
            "bms_realtime": 0x900E,
            "bms_alarms": 0x9016,
            "bms_version": 0x900B,
            "battery_current_limits": 0x0644,
        }
        calls = {(address, count) for address, count in transport.calls}
        for name, address in gated.items():
            block = snapshot["blocks"][name]
            assert block["outcome"] == "unsupported_by_mask", (name, block)
            assert block["fresh"] is False
            assert block["raw_words"] is None
            assert block["last_success"] is None
            assert block["capability_status"] == "unsupported"
            assert block["capability_mask"]["fresh"] is True
            assert block["capability_mask"]["self_bits_valid"] is True
            assert not any(call[0] == address for call in calls), name
    finally:
        owner.close()

    # Self-bits clear and malformed masks are capability_unknown, no request.
    (tmp_path / "invalid").mkdir()
    transport = MaskTransport(
        mask_overrides={0x0400: [0, 0, 0, 0], 0x9000: [0, 0, 0, 0]},
        responses={0x06C0: [1, 2, 3]})
    owner, _clock = _owner(
        tmp_path / "invalid", transport, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        addresses = {address for address, _count in transport.calls}
        assert 0x06CC not in addresses
        assert not any(0x0405 <= address <= 0x0416 for address in addresses)
        assert not any(0x9007 <= address <= 0x9017 for address in addresses)
        for name in ("state", "dc_bus_voltage", "fault_words_1_18",
                     "bms_realtime", "bms_alarms", "bms_version"):
            block = snapshot["blocks"][name]
            assert block["outcome"] == "capability_unknown", (name, block)
            assert block["fresh"] is False
            assert block["raw_words"] is None
            assert block["capability_status"] == "unknown"
    finally:
        owner.close()

    # Missing/failed masks also produce explicit skip outcomes, never a read.
    (tmp_path / "missing").mkdir()
    transport = MaskTransport(
        fail_addresses=(0x0500, 0x0400, 0x1100, 0x06C0))
    owner, _clock = _owner(
        tmp_path / "missing", transport, max_control_blocks_per_cycle=20)
    try:
        # Startup before any discovery: gated blocks are not acquired.
        initial = owner.snapshot()
        assert transport.calls == []
        for name in ("state", "dc_bus_voltage", "fault_words_1_18",
                     "energy_storage_mode", "load_total"):
            assert initial["blocks"][name]["outcome"] == "not_acquired"
            assert initial["blocks"][name]["fresh"] is False
        snapshot = owner.run_cycle()
        addresses = [address for address, _count in transport.calls]
        assert not any(address in (0x0404, 0x0504, 0x050C, 0x0514, 0x051C,
                                   0x06CC, 0x1110, 0x0405, 0x0432)
                       for address in addresses)
        for name in ("dc_bus_voltage", "fault_words_1_18",
                     "energy_storage_mode", "load_total"):
            block = snapshot["blocks"][name]
            assert block["outcome"] in ("capability_unknown", "mask_not_acquired",
                                        "unsupported_by_mask")
            assert block["fresh"] is False
            assert block["raw_words"] is None
    finally:
        owner.close()


def test_mi01_partial_mask_skips_only_unsupported_load_and_control_partial(
        tmp_path):
    masks = {
        0x0500: _mask_for(0x0500, (0x0504,)),
        0x0400: _mask_for(0x0400, (0x0405,)),
        0x06C0: _mask_for(0x06C0, (0x06CC,)),
        0x0640: _mask_for(0x0640, (0x0644,)),
        0x9000: _mask_for(0x9000, (0x900E, 0x900F, 0x9010, 0x9011,
                                   0x9012, 0x9013, 0x9014)),
        0x1100: _mask_for(0x1100, (0x1110,)),
        0x1180: _mask_for(0x1180, (0x1184, 0x1185)),
    }
    transport = MaskTransport(mask_overrides=masks)
    owner, _clock = _owner(
        tmp_path, transport, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        assert snapshot["blocks"]["load_total"]["outcome"] == "success"
        assert (0x0504, 1) in transport.calls
        for name, address in (("load_l1", 0x050C), ("load_l2", 0x0514),
                              ("load_l3", 0x051C)):
            assert snapshot["blocks"][name]["outcome"] == "unsupported_by_mask"
            assert snapshot["blocks"][name]["fresh"] is False
            assert not any(call[0] == address for call in transport.calls)
        fault = snapshot["blocks"]["fault_words_1_18"]
        assert fault["outcome"] == "unsupported_by_mask"
        assert fault["fresh"] is False
        assert fault["capability_mask"]["partial"] is True
        assert fault["supported_addresses"] == [0x0405]
        assert 0x0405 not in {a for a, _c in transport.calls}
        assert not any(0x0405 <= a <= 0x0416
                       for a, _c in transport.calls)
        # Multiword control partial support is explicit, never success.
        for name in ("bms_realtime", "bms_alarms", "bms_version",
                     "passive_schedule"):
            assert snapshot["blocks"][name]["outcome"] == "unsupported_by_mask"
            assert snapshot["blocks"][name]["fresh"] is False
        assert snapshot["blocks"]["dc_bus_voltage"]["outcome"] == "success"
    finally:
        owner.close()


def test_mi01_mask_change_invalidates_prior_success_and_recovery_reacquires(
        tmp_path):
    transport = MaskTransport()
    (tmp_path / "change").mkdir()
    owner, clock = _owner(
        tmp_path / "change", transport, max_control_blocks_per_cycle=20)
    try:
        first = owner.run_cycle()
        assert first["blocks"]["load_total"]["outcome"] == "success"
        assert first["blocks"]["load_total"]["fresh"] is True
        raw_before = list(first["blocks"]["load_total"]["raw_words"])
        # Capability mask changes to self-bits-only without supporting 0x0504.
        for index, word in enumerate(_self_bits_only(0x0500)):
            transport.words[0x0500 + index] = word
        clock.advance(1.0)
        calls_before = len(transport.calls)
        changed = owner.run_cycle()
        block = changed["blocks"]["load_total"]
        assert block["outcome"] == "unsupported_by_mask"
        assert block["fresh"] is False
        assert block["raw_words"] is None
        assert block["last_success"] is not None
        assert block["last_success"]["raw_words"] == raw_before
        assert block["last_success"]["stale"] is True
        assert not any(address == 0x0504 for address, _ in
                       transport.calls[calls_before:])
    finally:
        owner.close()

    # Communication recovery must reacquire masks before trusting support.
    (tmp_path / "recovery").mkdir()
    transport = MaskTransport(connection_lost_once=0x0480)
    owner, clock = _owner(
        tmp_path / "recovery", transport, max_control_blocks_per_cycle=20)
    try:
        failed = owner.run_cycle()
        assert failed["blocks"]["ac"]["fresh"] is False
        calls_first = len(transport.calls)
        first_addresses = [address for address, _ in transport.calls[:calls_first]]
        assert 0x06CC not in first_addresses
        assert 0x0405 not in first_addresses
        clock.advance(1.0)
        recovered = owner.run_cycle()
        new_calls = [address for address, _ in transport.calls[calls_first:]]
        for mask_base, gated in ((0x06C0, 0x06CC), (0x0400, 0x0405),
                                 (0x0640, 0x0644), (0x9000, 0x900E),
                                 (0x1100, 0x1110), (0x1180, 0x1184)):
            assert mask_base in new_calls
            assert gated in new_calls
            assert new_calls.index(mask_base) < new_calls.index(gated)
        assert recovered["blocks"]["dc_bus_voltage"]["fresh"] is True
        assert recovered["blocks"]["fault_words_1_18"]["fresh"] is True
        assert recovered["blocks"]["bms_realtime"]["fresh"] is True
    finally:
        owner.close()


# -- MI-03 selected-PCU attribution withholding ------------------------------

def test_mi03_owner_withholds_inconsistent_selector_bracket_but_keeps_raw(
        tmp_path):
    transport = MaskTransport(selector_sequence=[1, 2])
    owner, _clock = _owner(
        tmp_path, transport, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        selector_check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert selector_check["consistent"] is False
        assert selector_check["attribution"] == "withheld"
        assert selector_check["error_category"] == "selector_inconsistent"
        for name, expected_raw in (
                ("pcu_selector", [1]),
                ("pcu_state_temperature", [2, 21, 21]),
                ("pcu_electrical", [3990, 533, 1, 10])):
            block = snapshot["blocks"][name]
            assert block["outcome"] == "attribution_withheld", (name, block)
            assert block["fresh"] is False
            assert block["raw_words"] is None
            assert block["withheld_raw_words"] == expected_raw
            assert block["error_category"] == "selector_inconsistent"
            assert block["last_success"] is None
            assert block["selector_check"] == selector_check
        latest = snapshot_to_latest(
            snapshot, _snapshot_device(tmp_path), V06)
        assert not any(m["name"].startswith("pcu_selected") and
                       m.get("fresh") is True for m in latest["measurements"])
        assert not any(m["name"].startswith("pcu_selected")
                       for m in latest["measurements"])
        pcu_blocks = {b["name"]: b for b in latest["blocks"]
                      if b["name"] in ("pcu_selector",
                                       "pcu_state_temperature",
                                       "pcu_electrical")}
        assert pcu_blocks["pcu_electrical"]["outcome"] == "attribution_withheld"
        assert pcu_blocks["pcu_electrical"]["decode_outcome"] == "not_run"
        assert pcu_blocks["pcu_electrical"]["fresh"] is False
        assert pcu_blocks["pcu_electrical"]["withheld_raw_words"] == \
            [3990, 533, 1, 10]
    finally:
        owner.close()


def test_mi03_owner_withholds_unverified_or_mismatched_module_identity(
        tmp_path):
    transport = MaskTransport(selector_sequence=[1, 1])
    owner, _clock = _owner(
        tmp_path, transport, max_control_blocks_per_cycle=20)
    try:
        # Known module-1 identity is present but has no serial identity.
        owner._pcu_investigation_last_verified_result = {
            "modules": {
                "1": {"identity": {"module_id": 1, "serial_ascii": None,
                                   "raw_words": [1]}},
            },
        }
        snapshot = owner.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["consistent"] is True
        assert check["identity_verified"] is False
        assert check["identity_reason"] == "serial_identity_missing"
        for name in ("pcu_selector", "pcu_state_temperature",
                     "pcu_electrical"):
            block = snapshot["blocks"][name]
            assert block["outcome"] == "attribution_withheld"
            assert block["fresh"] is False
            assert block["raw_words"] is None
            assert block["withheld_raw_words"] is not None
    finally:
        owner.close()

    # Unexpected selector module id is withheld as an identity issue.
    (tmp_path / "unexpected").mkdir()
    transport = MaskTransport(selector_sequence=[3, 3])
    owner, _clock = _owner(
        tmp_path / "unexpected", transport, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        assert snapshot["blocks"]["pcu_electrical"]["outcome"] == \
            "attribution_withheld"
        assert snapshot["blocks"]["pcu_electrical"]["withheld_raw_words"] \
            is not None
    finally:
        owner.close()


def test_mi03_snapshot_projection_withholds_old_inconsistent_or_unverified(
        tmp_path):
    transport = MaskTransport()
    owner, _clock = _owner(
        tmp_path, transport, max_control_blocks_per_cycle=20)
    try:
        valid = owner.run_cycle()
    finally:
        owner.close()
    device = _snapshot_device(tmp_path)
    # Old-style snapshot with success/raw words but an inconsistent bracket.
    old_inconsistent = copy.deepcopy(valid)
    original_electrical = [3990, 533, 1, 10]
    for name, raw in (("pcu_selector", [1]),
                      ("pcu_state_temperature", [2, 21, 21]),
                      ("pcu_electrical", original_electrical)):
        block = old_inconsistent["blocks"][name]
        block["outcome"] = "success"
        block["fresh"] = True
        block["raw_words"] = list(raw)
        block.pop("withheld_raw_words", None)
        block["selector_check"] = {
            "consistent": False, "before_raw": [1], "after_raw": [2],
            "attribution": "withheld",
            "withheld_reason": "selector_inconsistent",
            "error_category": "selector_inconsistent",
        }
    latest = snapshot_to_latest(old_inconsistent, device, V06)
    assert not any(m["name"].startswith("pcu_selected")
                   for m in latest["measurements"])
    withheld_blocks = {b["name"]: b for b in latest["blocks"]
                       if b["name"] in ("pcu_selector",
                                        "pcu_state_temperature",
                                        "pcu_electrical")}
    assert withheld_blocks["pcu_electrical"]["outcome"] == "attribution_withheld"
    assert withheld_blocks["pcu_electrical"]["raw_words"] is None
    assert withheld_blocks["pcu_electrical"]["withheld_raw_words"] == \
        original_electrical
    assert withheld_blocks["pcu_electrical"]["fresh"] is False

    # Old-style snapshot with consistent selector bracket but no identity
    # evidence: selector ordinal alone is insufficient.
    old_unverified = copy.deepcopy(valid)
    for name, raw in (("pcu_selector", [1]),
                      ("pcu_state_temperature", [2, 21, 21]),
                      ("pcu_electrical", original_electrical)):
        block = old_unverified["blocks"][name]
        block["outcome"] = "success"
        block["fresh"] = True
        block["raw_words"] = list(raw)
        block["selector_check"] = {
            "consistent": True, "before_raw": [1], "after_raw": [1],
        }
        for key in ("withheld_raw_words", "withheld_reason",
                    "attribution_withheld"):
            block.pop(key, None)
    latest = snapshot_to_latest(old_unverified, device, V06)
    assert not any(m["name"].startswith("pcu_selected")
                   for m in latest["measurements"])
    withheld = {b["name"]: b for b in latest["blocks"]
                if b["name"] == "pcu_electrical"}["pcu_electrical"]
    assert withheld["outcome"] == "attribution_withheld"
    assert withheld["attribution_withheld"] is True
    assert "identity_unverified" in (withheld["decode_error"] or "")

    # Serial/module identity contradiction with snapshot identity evidence.
    mismatch = copy.deepcopy(valid)
    mismatch["pcu_investigation_last_verified"] = {
        "contract": "ari_sofar_pcu_investigation_v1",
        "outcome": "success", "ok": True,
        "restoration_required": False, "restoration_verified": True,
        "sequential": True, "simultaneous": False,
        "modules": {"1": {
            "selector": 1, "module_id": 1, "captured": True,
            "captured_at": valid["generated_at"],
            "identity": {"module_id": 1, "serial_ascii": "SERIAL-ONE",
                         "raw_words": [1, 0, 0, 0, 0, 0]},
            "state_temperature": {"outcome": "success"},
            "electrical": {"outcome": "success"},
        }},
    }
    for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
        check = dict(mismatch["blocks"][name]["selector_check"])
        check["identity_verified"] = True
        check["identity_serial_ascii"] = "DIFFERENT-SERIAL"
        mismatch["blocks"][name]["selector_check"] = check
    latest = snapshot_to_latest(mismatch, device, V06)
    assert not any(m["name"].startswith("pcu_selected")
                   for m in latest["measurements"])


def test_mi03_automatic_dual_requires_identity_and_restoration_qualification():
    def ascii_words(text):
        data = text.encode("ascii").ljust(20, b"\x00")[:20]
        return [(data[index] << 8) | data[index + 1]
                for index in range(0, 20, 2)]

    def module_entry(module_id, serial):
        raw_identity = [module_id] + ascii_words(serial)
        return {
            "fresh": True,
            "captured_at": "2026-12-26T10:00:00+00:00",
            "serial_ascii": serial,
            "identity_raw_words": raw_identity,
            "data": {
                "identity": {
                    "module_id": module_id, "serial_ascii": serial,
                    "serial_words": raw_identity[1:],
                },
                "state_temperature": {
                    "state_code": 2, "state_label": "Normal",
                    "internal_temperature_c": 21.0,
                    "radiator1_temperature_c": 20.0,
                },
                "electrical": {
                    "hv_voltage_v": 400.0, "lv_voltage_v": 53.0,
                    "lv_current_a": 0.5, "lv_power_w": 50.0,
                },
            },
            "raw_blocks": {
                "identity": {"outcome": "success", "raw_words": raw_identity,
                             "request_started_at": "2026-12-26T10:00:00+00:00",
                             "response_received_at": "2026-12-26T10:00:00+00:00"},
                "state_temperature": {
                    "outcome": "success", "raw_words": [2, 21, 20],
                    "request_started_at": "2026-12-26T10:00:00+00:00",
                    "response_received_at": "2026-12-26T10:00:00+00:00"},
                "electrical": {
                    "outcome": "success", "raw_words": [4000, 530, 5, 5],
                    "request_started_at": "2026-12-26T10:00:00+00:00",
                    "response_received_at": "2026-12-26T10:00:00+00:00"},
            },
        }

    snapshot = {
        "catalogue_id": "sofar_hyd_g3_v06",
        "catalogue_version": "0.6.0",
        "config_digest": "synthetic-digest",
        "sequence": 1,
        "generated_at": "2026-12-26T10:00:05+00:00",
        "cycle_started_at": "2026-12-26T10:00:00+00:00",
        "cycle_completed_at": "2026-12-26T10:00:05+00:00",
        "communication_outcome": "success",
        "source": "local_acquisition",
        "read_only": True,
        "physical_write_capability": False,
        "gateway": {"channel": "inverter_1", "slave_id": 1,
                    "gateway_session_id": "session-1"},
        "blocks": {},
        "pcu_dual": {
            "contract": "ari_sofar_pcu_dual_v1", "enabled": True,
            "restoration": {"required": True, "verified": False,
                            "status": "pending"},
            "modules": {"1": module_entry(1, "ARI-PCU-0001"),
                        "2": module_entry(2, "ARI-PCU-0002")},
        },
    }
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=None,
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", poll_interval=1.0)
    latest = snapshot_to_latest(snapshot, device, V06)
    by_name = {item["name"]: item for item in latest["measurements"]}
    for name in ("pcu_module_1_lv_power_w", "pcu_module_2_lv_power_w"):
        assert by_name[name]["fresh"] is False
        assert by_name[name]["freshness"] == "last_verified"
    # Raw identity mismatch invalidates automatic module qualification.
    broken = copy.deepcopy(snapshot)
    broken["pcu_dual"]["modules"]["1"]["data"]["identity"]["serial_ascii"] = \
        "WRONG"
    broken["pcu_dual"]["modules"]["1"]["data"]["identity"]["module_id"] = 1
    broken["pcu_dual"]["modules"]["1"]["raw_blocks"]["identity"][
        "raw_words"] = [1] + ascii_words("OTHER")
    latest = snapshot_to_latest(broken, device, V06)
    by_name = {item["name"]: item for item in latest["measurements"]}
    assert not any(name.startswith("pcu_module_1_")
                   for name in by_name)


# -- MI-04 unresolved BMS capacity unit --------------------------------------

def test_mi04_capacity_unit_is_unresolved_and_raw_value_preserved(tmp_path):
    catalogue = load_auxiliary(
        ROOT / "registers/sofar_g3_aux_122_candidate6.toml")
    definition = next(d for d in catalogue.definitions
                      if d.id == "bms_realtime_capacity")
    assert definition.unit != "%"
    assert definition.unit in ("raw", "unresolved")
    assert _projected_unit("bms_realtime_capacity", "%") == \
        ("unresolved", "unresolved")
    transport = DiagnosticFakeTransport(bms_words={
        0x900E: 910, 0x900F: 525, 0x9010: 65386, 0x9011: 22,
        0x9012: 91, 0x9013: 100, 0x9014: 0, 0x9015: 0,
    })
    run_plan(tmp_path, ("bms",), transport)
    database = tmp_path / "evidence.sqlite"
    plan = EvidenceQueries(database).extended_diagnostics(
        DIAG_DEVICE.id)["plans"]["bms"]
    bms_block = next(block for block in plan["blocks"]
                     if block["parameter_id"] == "bms_realtime")
    capacity = bms_block["value"]["fields"]["bms_realtime_capacity"]
    assert capacity["value"] == 910
    assert capacity["raw_words"] == [910]
    assert capacity["unit"] != "%"
    assert capacity["unit"] in ("raw", "unresolved")
    now = datetime.now(timezone.utc)
    history = EvidenceQueries(database).diagnostic_history(
        DIAG_DEVICE.id, "diagnostics_bms", "bms_realtime_capacity",
        (now - timedelta(hours=1)).isoformat(),
        (now + timedelta(hours=1)).isoformat())
    assert history["points"]
    point = history["points"][-1]
    assert point["value"] == 910
    assert point["raw_words"] == [910]
    assert point["unit"] != "%"
    assert point["unit"] in ("raw", "unresolved")


# -- MI-05 snapshot provenance validation/projection -------------------------

def _valid_owner_snapshot(tmp_path):
    transport = MaskTransport()
    owner, _clock = _owner(
        tmp_path, transport, max_control_blocks_per_cycle=20)
    _seed_known_pcu_identities(owner)
    try:
        return owner.run_cycle()
    finally:
        owner.close()


def test_mi05_catalogue_mismatch_missing_and_block_provenance_withhold(
        tmp_path):
    snapshot = _valid_owner_snapshot(tmp_path)
    device = _snapshot_device(tmp_path)
    mismatched = copy.deepcopy(snapshot)
    mismatched["catalogue_id"] = "different_catalogue"
    latest = snapshot_to_latest(mismatched, device, V06)
    assert latest["measurements"] == []
    assert latest["projection_validation"]["decode_withheld"] is True
    assert any("snapshot_catalogue_id_mismatch" in error
               for error in latest["projection_validation"]["errors"])
    for block in latest["blocks"]:
        assert block["decode_outcome"] == "not_run"
        assert block["decode_error"]
        assert block["raw_words"] is not None
        assert block["provenance"]
    assert latest["snapshot"]["provenance"]["catalogue_id"] == \
        "different_catalogue"
    assert latest["snapshot"]["decode_withheld"] is True

    unassigned = snapshot_to_latest(copy.deepcopy(snapshot), device, None)
    assert unassigned["measurements"] == []
    assert any("assigned_catalogue_missing" in error
               for error in unassigned["projection_validation"]["errors"])
    assert all(block["decode_outcome"] == "not_run"
               for block in unassigned["blocks"])

    version_mismatch = copy.deepcopy(snapshot)
    version_mismatch["catalogue_version"] = "99.99.99"
    latest = snapshot_to_latest(version_mismatch, device, V06)
    assert latest["measurements"] == []
    assert any("snapshot_catalogue_version_mismatch" in error
               for error in latest["projection_validation"]["errors"])

    # Block-level provenance mismatch withholds only that block's decode.
    block_mismatch = copy.deepcopy(snapshot)
    block_mismatch["blocks"]["battery"]["provenance"]["config_digest"] = \
        "different-digest"
    block_mismatch["blocks"]["pv"]["provenance"]["gateway_session_id"] = \
        "other-session"
    block_mismatch["gateway"]["gateway_session_id"] = "session-1"
    for name, block in block_mismatch["blocks"].items():
        block["provenance"]["gateway_session_id"] = "session-1"
    block_mismatch["blocks"]["pv"]["provenance"]["gateway_session_id"] = \
        "other-session"
    latest = snapshot_to_latest(block_mismatch, device, V06)
    blocks = {item["name"]: item for item in latest["blocks"]}
    assert blocks["battery"]["decode_outcome"] == "not_run"
    assert "block_config_digest_mismatch" in blocks["battery"]["decode_error"]
    assert blocks["pv"]["decode_outcome"] == "not_run"
    assert "block_gateway_session_mismatch" in blocks["pv"]["decode_error"]
    assert blocks["ac"]["decode_outcome"] == "success"
    names = {m["name"] for m in latest["measurements"]}
    assert "battery1_power" not in names
    assert "ac_voltage_l1" in names


def test_mi05_failed_stale_block_provenance_roundtrip_and_age(tmp_path):
    snapshot = _valid_owner_snapshot(tmp_path)
    device = _snapshot_device(tmp_path)
    roundtrip = snapshot_to_latest(snapshot, device, V06)
    measurements = {m["name"]: m for m in roundtrip["measurements"]}
    battery_power = measurements["battery1_power"]
    assert battery_power["value"] == 100.0
    assert battery_power["raw_words"] == [10]
    assert battery_power["decode_outcome"] == "success"
    assert roundtrip["snapshot"]["config_digest"] == \
        snapshot["config_digest"]
    assert roundtrip["provenance"]["catalogue_id"] == snapshot["catalogue_id"]
    assert roundtrip["provenance"]["gateway_channel"] == \
        snapshot["gateway"]["channel"]
    block_item = {b["name"]: b for b in roundtrip["blocks"]}["battery"]
    assert block_item["provenance"] == snapshot["blocks"]["battery"]["provenance"]
    assert battery_power["provenance"] == \
        snapshot["blocks"]["battery"]["provenance"]
    assert battery_power["raw_block_reference"]["snapshot_sequence"] == \
        snapshot["sequence"]
    assert battery_power["raw_block_reference"]["block_name"] == "battery"
    assert battery_power["snapshot_catalogue_id"] == snapshot["catalogue_id"]

    # Failed block: no success decode; last_success is preserved as stale.
    failed = copy.deepcopy(snapshot)
    failed_block = failed["blocks"]["battery"]
    last_success = copy.deepcopy(failed_block)
    last_success["stale"] = False
    failed_block["outcome"] = "communication_error"
    failed_block["fresh"] = False
    failed_block["raw_words"] = None
    failed_block["error"] = "synthetic timeout"
    failed_block["error_category"] = "timeout"
    failed_block["last_success"] = last_success
    latest = snapshot_to_latest(failed, device, V06)
    item = {b["name"]: b for b in latest["blocks"]}["battery"]
    assert item["outcome"] == "communication_error"
    assert item["decode_outcome"] == "not_run"
    assert item["fresh"] is False
    assert item["stale"] is True
    assert item["last_success"]["raw_words"] == \
        snapshot["blocks"]["battery"]["raw_words"]
    assert item["last_success"]["stale"] is True
    assert item["last_success"]["fresh"] is False
    names = {m["name"] for m in latest["measurements"]}
    assert not any(name.startswith("battery1_") for name in names)

    # Age is computed from response timestamp + snapshot reference, never the
    # download/wall-clock time; out-of-age blocks are stale without values.
    aged = copy.deepcopy(snapshot)
    generated = "2020-01-01T00:00:30+00:00"
    aged["generated_at"] = generated
    aged["cycle_completed_at"] = generated
    aged["cycle_started_at"] = "2020-01-01T00:00:00+00:00"
    for block in aged["blocks"].values():
        block["request_started_at"] = "2020-01-01T00:00:10+00:00"
        block["response_received_at"] = "2020-01-01T00:00:20+00:00"
        block["age_s"] = 999.0
        block["max_age_s"] = 30.0
        block["fresh"] = True
    aged["blocks"]["battery"]["response_received_at"] = \
        "2020-01-01T00:00:20+00:00"
    aged["blocks"]["pv"]["response_received_at"] = \
        "2019-12-31T23:58:00+00:00"
    latest = snapshot_to_latest(aged, device, V06)
    by_name = {m["name"]: m for m in latest["measurements"]}
    assert by_name["battery1_power"]["measurement_age_s"] == \
        pytest.approx(10.0)
    assert by_name["battery1_power"]["fresh"] is True
    assert not any(name.startswith("pv1_") for name in by_name)
    pv_block = {b["name"]: b for b in latest["blocks"]}["pv"]
    assert pv_block["fresh"] is False
    assert pv_block["stale"] is True
    assert pv_block["decode_outcome"] == "not_run"
    assert pv_block["decode_error"] == "block_stale_outside_max_age"


# -- MI-07 mask self-bit validation in auxiliary/metadata gating -------------

def test_mi07_auxiliary_probe_selfbits_invalid_or_malformed_skips_gated(tmp_path):
    root = Path(__file__).parents[1]
    device = replace(
        get_device(load_settings(root / "config.example.toml"), "inverter_lab"),
        poll_interval=0.07)

    class BadMask:
        def __init__(self, mask_words):
            self.mask_words = mask_words
            self.requests = []

        def read_holding_registers(self, address, count):
            self.requests.append((address, count))
            if address == 0x1000:
                return list(self.mask_words)
            return [0] * count

    for bad_mask, expected in (
            ([0x0100, 0, 0, 0], "capability_unknown"),
            ([0x0100, 0, 0], "mask_unavailable")):
        transport = BadMask(bad_mask)
        store = Store(tmp_path / f"aux-{len(bad_mask)}.sqlite")
        try:
            _sid, results = bounded_investigation(
                device, transport,
                load_catalogue(root / "registers/sofar_hyd_g3.toml"),
                load_auxiliary(AUX_CATALOGUE), store,
                ids=("config_basic_mask", "parallel_control",
                     "unbalanced_support"),
                min_slack=0.005)
            if len(bad_mask) == 4:
                assert results[0] == ("config_basic_mask", "success")
            else:
                assert results[0] == ("config_basic_mask", "malformed_response")
            assert dict(results)["parallel_control"] == expected
            assert dict(results)["unbalanced_support"] == expected
            assert not any(address in (0x1035, 0x1038)
                           for address, _count in transport.requests)
        finally:
            store.close()


def test_mi07_metadata_discovery_selfbits_invalid_or_malformed_skips_gated(
        tmp_path):
    class BadBmsMask(BmsFake):
        def __init__(self, response, **kwargs):
            super().__init__(**kwargs)
            self.bad_response = response

        def read_holding_registers(self, address, count):
            if address == 0x9000:
                self.calls.append((address, count))
                return list(self.bad_response)
            return super().read_holding_registers(address, count)

    for index, (response, expected) in enumerate((
            ([0x0000, 0x0000, 0xFF80, 0x0000], "capability_unknown"),
            ([1, 2, 3], "mask_unavailable"))):
        database = tmp_path / f"meta-bms-{index}.sqlite"
        store = Store(database)
        try:
            fake = BadBmsMask(response)
            job = MetadataDiscovery(
                load_auxiliary(ROOT / "registers/sofar_g3_aux_122_candidate4.toml"),
                3600, include_bms=True)
            run_steps(job, store, fake, count=len(job._reads()) + 1)
            bms_calls = [call for call in fake.calls
                         if 0x9007 <= call[0] <= 0x9017]
            assert bms_calls == []
            with sqlite3.connect(database) as db:
                outcomes = dict(db.execute(
                    "SELECT parameter_id,outcome FROM auxiliary_blocks "
                    "WHERE parameter_id IN ('bms_manufacturer','bms_alarms',"
                    "'bms_version')"))
            assert outcomes
            assert all(value == expected for value in outcomes.values())
        finally:
            store.close()

    # Non-BMS identity mask with clear self-bits never authorizes a read.
    class BadIdentityMask(MetaFake):
        def read_holding_registers(self, address, count):
            if address in (0x0040, 0x0440, 0x06C0):
                self.calls.append((address, count))
                return [0, 0, 0, 0]
            return super().read_holding_registers(address, count)

    database = tmp_path / "meta-id.sqlite"
    store = Store(database)
    try:
        fake = BadIdentityMask()
        job = MetadataDiscovery(META_CAT, 3600)
        run_steps(job, store, fake)
        assert not any(address in (0x0445, 0x044D, 0x044F, 0x0453,
                                   0x0457, 0x06ED)
                       for address, _count in fake.calls)
        with sqlite3.connect(database) as db:
            outcomes = dict(db.execute(
                "SELECT parameter_id,outcome FROM auxiliary_blocks "
                "WHERE parameter_id IN ('inverter_serial_14',"
                "'inverter_rated_power')"))
        assert outcomes["inverter_serial_14"] == "capability_unknown"
        assert outcomes["inverter_rated_power"] == "capability_unknown"
    finally:
        store.close()


# -- MI-08 partial-mask reviewed plan-block identity in queries --------------

def test_mi08_partial_fault_and_bms_runs_keep_reviewed_plan_identity(tmp_path):
    fault_mask = _mask_for(0x0400, (0x0405, 0x0406, 0x0407))
    transport = DiagnosticFakeTransport(
        mask_overrides={0x0400: tuple(fault_mask)},
        fault_words={0x0406: 1 << 3})
    run_plan(tmp_path, ("fault_status",), transport)
    assert (0x0405, 3) in transport.calls
    assert not any(0x0408 <= address <= 0x0416
                   for address, _count in transport.calls)
    database = tmp_path / "evidence.sqlite"
    queries = EvidenceQueries(database)
    plan = queries.extended_diagnostics(
        DIAG_DEVICE.id)["plans"]["fault_status"]
    observations = plan["latest_field_observations"]
    assert "fault_words_1_18" in observations
    entry = observations["fault_words_1_18"]
    assert entry["parameter_id"] == "fault_words_1_18_0405"
    assert entry["plan_block_name"] == "fault_words_1_18"
    assert entry["raw_words"] == [0, 8, 0]
    assert entry["response_received_at"]
    assert entry["value"]["plan_block_name"] == "fault_words_1_18"
    assert entry["value"]["fields"]["fault_word_2"]["value"] == 8
    with sqlite3.connect(database) as db:
        stored = db.execute(
            """SELECT b.parameter_id, v.value_json FROM auxiliary_blocks b
               JOIN auxiliary_values v ON v.block_id=b.block_id
               WHERE b.parameter_id='fault_words_1_18_0405'""").fetchone()
    assert stored is not None
    assert "fault_words_1_18" in stored[1]

    # Partial BMS realtime run (0x9015 unsupported) remains queryable under
    # the reviewed parent plan block and bms_status_evidence sees it exactly.
    (tmp_path / "bms").mkdir()
    bms_mask = _mask_for(
        0x9000,
        [address for address in range(0x9000, 0x9020)
         if address != 0x9015])
    bms_transport = DiagnosticFakeTransport(
        mask_overrides={0x9000: tuple(bms_mask)},
        bms_words={0x900E: 910, 0x900F: 525, 0x9010: 65386,
                   0x9011: 22, 0x9012: 91, 0x9013: 100,
                   0x9014: 0, 0x9015: 0x8000})
    run_plan(tmp_path / "bms", ("bms",), bms_transport)
    assert not any(address == 0x9015
                   for address, _count in bms_transport.calls)
    bms_database = tmp_path / "bms" / "evidence.sqlite"
    bms_queries = EvidenceQueries(bms_database)
    bms_plan = bms_queries.extended_diagnostics(
        DIAG_DEVICE.id)["plans"]["bms"]
    bms_observations = bms_plan["latest_field_observations"]
    assert "bms_realtime" in bms_observations
    partial = bms_observations["bms_realtime"]
    assert partial["parameter_id"] == "bms_realtime_900E"
    assert partial["plan_block_name"] == "bms_realtime"
    assert partial["raw_words"] == [910, 525, 65386, 22, 91, 100, 0]
    assert partial["value"]["fields"]["bms_realtime_capacity"]["value"] == 910
    status = bms_queries.bms_status_evidence(DIAG_DEVICE.id)
    assert status["sources_available"]["bms_realtime"] is True
    cell_temperature = status["temperature"]["bms_cell_average_temperature"]
    assert cell_temperature["value"] == pytest.approx(2.2)
    assert cell_temperature["raw_words"] == [22]
    assert cell_temperature["observed_at"] == partial["response_received_at"]


def test_mi03_owner_selector_only_withheld_and_known_identity_fresh(tmp_path):
    (tmp_path / "no-identity").mkdir()
    transport = MaskTransport()
    owner, _clock = _owner(
        tmp_path / "no-identity", transport, max_control_blocks_per_cycle=20)
    try:
        snapshot = owner.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["consistent"] is True
        assert check["identity_verified"] is False
        assert check["identity_reason"] == "serial_identity_missing"
        assert check["attribution"] == "withheld"
        for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
            assert snapshot["blocks"][name]["outcome"] == "attribution_withheld"
            assert snapshot["blocks"][name]["fresh"] is False
            assert snapshot["blocks"][name]["withheld_raw_words"] is not None
    finally:
        owner.close()

    (tmp_path / "known").mkdir()
    transport2 = MaskTransport()
    owner2, _clock2 = _owner(
        tmp_path / "known", transport2, max_control_blocks_per_cycle=20)
    _seed_known_pcu_identities(owner2)
    try:
        snapshot = owner2.run_cycle()
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["consistent"] is True
        assert check["identity_verified"] is True
        assert check["identity_serial_ascii"] == "ARI-PCU-0001"
        assert check["attribution"] == "verified"
        for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
            assert snapshot["blocks"][name]["outcome"] == "success"
            assert snapshot["blocks"][name]["fresh"] is True
            assert snapshot["blocks"][name]["raw_words"] is not None
    finally:
        owner2.close()


def test_mi03_recorder_and_energy_withhold_old_style_selector_check(tmp_path):
    from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
    from ari_sofar.local_acquisition.recorder import LocalAcquisitionRecorder
    base = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    old_check = {"consistent": True, "before_raw": [1], "after_raw": [1]}
    snapshot = {
        "contract": "ari_sofar_local_acquisition_snapshot_v1",
        "device_id": "inverter_home", "sequence": 1,
        "generated_at": base.isoformat(),
        "cycle_started_at": base.isoformat(),
        "cycle_completed_at": base.isoformat(),
        "communication_outcome": "success",
        "gateway": {"channel": "inverter_1", "slave_id": 1,
                    "gateway_session_id": "s1"},
        "config_digest": "digest",
        "blocks": {
            "battery": {"name": "battery", "address": 0x0604, "count": 6,
                        "outcome": "success", "fresh": True,
                        "raw_words": [4000, 26, 10, 7, 70, 99],
                        "request_started_at": base.isoformat(),
                        "response_received_at": base.isoformat()},
            "pcu_selector": {
                "name": "pcu_selector", "address": 0x6044, "count": 1,
                "outcome": "success", "fresh": True, "raw_words": [1],
                "selector_check": old_check,
                "request_started_at": base.isoformat(),
                "response_received_at": base.isoformat()},
            "pcu_state_temperature": {
                "name": "pcu_state_temperature", "address": 0x6020, "count": 3,
                "outcome": "success", "fresh": True, "raw_words": [2, 21, 21],
                "selector_check": old_check,
                "request_started_at": base.isoformat(),
                "response_received_at": base.isoformat()},
            "pcu_electrical": {
                "name": "pcu_electrical", "address": 0x602C, "count": 4,
                "outcome": "success", "fresh": True,
                "raw_words": [3990, 533, 1, 10],
                "selector_check": old_check,
                "request_started_at": base.isoformat(),
                "response_received_at": base.isoformat()},
        },
    }
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
    try:
        recorder.record_snapshot(snapshot)
        history = recorder.query_history(
            start=base.isoformat(),
            end=(base + timedelta(seconds=1)).isoformat(),
            channels=["pcu_selected_lv_power_w"], limit=10, include_raw=True)
        sample = history["samples"][0]
        assert sample["value"] is None
        assert sample["quality"] == "attribution_withheld"
        assert sample["fresh"] is False
        assert sample["raw_words"] == [3990, 533, 1, 10]
        integrator = EnergyIntegrator(device_id="inverter_home")
        integrator.ingest(snapshot, [], base)
        at2 = base + timedelta(seconds=2)
        snapshot2 = copy.deepcopy(snapshot)
        snapshot2["sequence"] = 2
        snapshot2["generated_at"] = at2.isoformat()
        integrator.ingest(snapshot2, [], at2)
        assert "integrated_pcu_1_lv_net_wh" not in integrator.counters or \
            integrator.counters["integrated_pcu_1_lv_net_wh"]["value_wh"] == 0.0
        assert integrator.pcu_modules == set()
    finally:
        recorder.close()


def test_mi05_missing_config_gateway_or_block_provenance_withholds(tmp_path):
    snapshot = _valid_owner_snapshot(tmp_path)
    device = _snapshot_device(tmp_path)
    for mutate, error in (
        (lambda doc: doc.pop("config_digest"), "snapshot_config_digest"),
        (lambda doc: doc.pop("gateway"), "snapshot_gateway_identity_missing"),
        (lambda doc: doc["blocks"]["battery"].pop("provenance"),
         "block_provenance_missing"),
    ):
        case = copy.deepcopy(snapshot)
        mutate(case)
        latest = snapshot_to_latest(case, device, V06)
        if error == "block_provenance_missing":
            assert latest["projection_validation"]["decode_withheld"] is False
            bounds = {b["name"]: b for b in latest["blocks"]}
            assert bounds["battery"]["decode_outcome"] == "not_run"
            assert "block_provenance_missing" in bounds["battery"]["decode_error"]
            names = {m["name"] for m in latest["measurements"]}
            assert "battery1_power" not in names
            assert "ac_voltage_l1" in names
        else:
            assert latest["projection_validation"]["decode_withheld"] is True, error
            assert any(error in item for item in
                       latest["projection_validation"]["errors"])
            assert latest["measurements"] == []


def test_mi05_malformed_pcu_identity_words_withheld_without_crash(tmp_path):
    snapshot = _valid_owner_snapshot(tmp_path)
    device = _snapshot_device(tmp_path)
    snapshot["pcu_investigation_last_verified"] = {
        "contract": "ari_sofar_pcu_investigation_v1",
        "outcome": "success", "ok": True,
        "restoration_required": False, "restoration_verified": True,
        "sequential": True, "simultaneous": False,
        "modules": {"1": {
            "selector": 1, "module_id": 1, "captured": True,
            "captured_at": snapshot["generated_at"],
            "identity": {"module_id": 1, "serial_ascii": "ARI-PCU-0001",
                         "raw_words": ["bad"]},
            "state_temperature": {"outcome": "success"},
            "electrical": {"outcome": "success"},
        }},
    }
    latest = snapshot_to_latest(snapshot, device, V06)
    assert latest["measurements"]
    assert not any(m["name"].startswith("pcu_selected")
                   for m in latest["measurements"])
    block = {b["name"]: b for b in latest["blocks"]}["pcu_electrical"]
    assert block["outcome"] == "attribution_withheld"
    assert block["fresh"] is False
