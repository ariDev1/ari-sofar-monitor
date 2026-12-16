"""Synthetic-only regression tests for external-control / Passive Mode research.

No test opens a production serial device, logger, gateway or operational
database. All device responses are simulated; the single loopback gateway test
uses the existing fake-serial gateway fixture with an isolated temp token/db.
"""
from dataclasses import replace
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import tomllib
import uuid

import pytest

from ari_sofar.acquisition import BLOCKS, acquisition_plan
from ari_sofar.auxiliary import decode_auxiliary, load_auxiliary, mask_supports
from ari_sofar.catalogue import load_catalogue
from ari_sofar.decoder import decode_words
from ari_sofar.devices import get_device, load_settings
from ari_sofar.ems_research import (
    REVIEWED_REQUESTS,
    EMS_CATALOGUE, EMS_CATALOGUE_ID, EMS_CATALOGUE_VERSION,
    EMS_DECODER_VERSION, EmsAllowlistTransport, authorized_request_pairs,
    load_ems_catalogue, outcome_counts, request_plan_document,
    run_ems_diagnostic)
from ari_sofar.storage import Store
from ari_sofar.transport.errors import (TransportConfigurationError,
                                         TransportModbusExceptionError)
from ari_sofar.transport.factory import build_transport, supported_transport_ids
from ari_sofar.web.ownership import ServiceOwnership

ROOT = Path(__file__).parents[1]
CATALOGUE_PATH = ROOT / "registers/sofar_hyd_g3_ems_research.toml"
ALL_REMOTE1_MASK = [0, 0, 0x0007, 0xFFFF]
ALL_REMOTE3_MASK = [0, 0, 0, 0x1FFF]


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeTransport:
    """Records FC03 reads only and simulates responses/errors; no writes exist."""

    def __init__(self, responses=None, errors=None):
        self.calls = []
        self.responses = dict(responses or {})
        self.errors = {key: list(values) if isinstance(values, list) else [values]
                       for key, values in (errors or {}).items()}
        self.disconnected = False

    def read_holding_registers(self, address, count):
        key = (address, count)
        self.calls.append(key)
        if key in self.errors and self.errors[key]:
            raise self.errors[key].pop(0)
        value = self.responses.get(key, [0] * count)
        return list(value)

    def disconnect(self):
        self.disconnected = True

    def write_holding_register(self, *_args, **_kwargs):
        raise AssertionError("register writes are forbidden")

    def write_multiple_registers(self, *_args, **_kwargs):
        raise AssertionError("register writes are forbidden")


def _device():
    return get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")


def _run(tmp_path, responses=None, errors=None, *, minute_interval=0.25):
    tmp_path.mkdir(parents=True, exist_ok=True)
    device = _device()
    store = Store(tmp_path / "ems.sqlite")
    clock = FakeClock()
    transport = FakeTransport(responses=responses, errors=errors)
    snapshot_id, ledger = run_ems_diagnostic(
        device, transport, store, load_ems_catalogue(),
        clock=clock.monotonic, sleeper=clock.sleep,
        min_request_interval_s=minute_interval)
    return store, transport, clock, snapshot_id, ledger


def test_catalogue_is_separate_disabled_and_documents_conflicts():
    raw = tomllib.loads(CATALOGUE_PATH.read_text(encoding="utf-8"))
    assert raw["catalogue_id"] == EMS_CATALOGUE_ID
    assert raw["version"] == EMS_CATALOGUE_VERSION
    assert raw["research_only"] is True
    assert raw["enabled_by_default"] is False
    assert raw["application_write_permission"] is False
    assert raw["protocol_function_code"] == 3
    assert "extends" not in raw
    assert all(row["function_code"] == 3 for row in raw["register"])
    assert all(row["access"] in ("R", "RW") for row in raw["register"])
    assert all(row["source"] and row["applicability"] for row in raw["register"])

    catalogue = load_ems_catalogue()
    assert catalogue.id == EMS_CATALOGUE_ID
    assert catalogue.version == EMS_CATALOGUE_VERSION
    definitions = {d.id: d for d in catalogue.definitions}
    assert len(definitions) == len(catalogue.definitions) == 33
    assert len({d.address for d in catalogue.definitions}) == len(definitions)
    required = {
        "remote_control_mask", "remote_on_off_control", "power_control_flags",
        "active_export_limit", "active_import_limit", "reactive_power_setpoint",
        "power_factor_setpoint", "active_power_limit_speed",
        "reactive_power_response_time", "svg_fixed_reactive_power_setting",
        "energy_storage_mode", "timed_control_enable", "remote3_mask",
        "passive_timeout", "passive_timeout_action", "passive_manual_gdes",
        "passive_battery_min", "passive_battery_max",
    }
    assert required <= set(definitions)
    assert definitions["energy_storage_mode"].address == 0x1110
    assert definitions["energy_storage_mode"].enum == {
        0: "self_consumption", 1: "time_of_use_tariff",
        2: "timed_charge_discharge", 3: "passive", 4: "peak_shaving"}
    assert decode_auxiliary(definitions["energy_storage_mode"], [5]) == {
        "value": 5, "interpretation": None, "status": "unknown_enumeration"}
    gdes = definitions["passive_manual_gdes"]
    assert (gdes.address, gdes.count, gdes.data_type, gdes.word_order) == (
        0x1187, 2, "I32", "high_first")
    assert "positive = grid to system" in gdes.applicability
    assert "opposite to SOFAR telemetry 0x0488" in gdes.applicability
    blo = definitions["passive_battery_min"]
    assert (blo.address, blo.count, blo.data_type) == (0x1189, 2, "I32")
    assert "CONFLICT" in blo.applicability
    assert "positive = charging" in blo.applicability
    bup = definitions["passive_battery_max"]
    assert (bup.address, bup.count, bup.data_type) == (0x118B, 2, "I32")
    assert "positive = charging" in bup.applicability
    assert "118D" in next(
        d.source for d in catalogue.definitions
        if d.id == "legacy_passive_manual_gdzup")
    assert definitions["legacy_passive_scheduler_management_mode"].address == 0x11A9
    assert definitions["passive_timeout"].address == 0x1184
    assert definitions["passive_timeout_action"].enum == {
        0: "force_standby", 1: "restore_previous_energy_storage_mode"}
    assert definitions["remote3_mask"].address == 0x1180

    # Separate from production acquisition/diagnostics: no reviewed production
    # allowlist or example config references the EMS research catalogue/plan.
    from ari_sofar import auxiliary_probe, diagnostics
    new_ems_specific = {
        "remote3_mask", "passive_timeout", "passive_timeout_action",
        "passive_manual_gdes", "passive_battery_min", "passive_battery_max",
        "remote_on_off_control", "svg_fixed_reactive_power_setting",
        "timed_control_enable", "legacy_passive_manual_gdzup",
    }
    assert not (new_ems_specific & set(auxiliary_probe.REVIEWED))
    assert "registers/sofar_hyd_g3_ems_research.toml" not in (
        ROOT / "config.example.toml").read_text(encoding="utf-8")
    for source in (ROOT / "src/ari_sofar/acquisition.py",
                   ROOT / "src/ari_sofar/diagnostics.py",
                   ROOT / "src/ari_sofar/auxiliary_probe.py",
                   ROOT / "src/ari_sofar/web/application.py"):
        assert "ems_research" not in source.read_text(encoding="utf-8")
    electrical = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    assert acquisition_plan(electrical) == BLOCKS
    diag_catalogue = diagnostics.load_diagnostic_catalogue(
        ROOT / "registers/sofar_g3_aux_122_candidate6.toml")
    assert not (new_ems_specific & {d.id for d in diag_catalogue.definitions})
    assert load_auxiliary(CATALOGUE_PATH).id == EMS_CATALOGUE_ID


def test_i32_widths_signed_values_and_word_order(tmp_path):
    definitions = {d.id: d for d in load_ems_catalogue().definitions}
    gdes = definitions["passive_manual_gdes"]
    assert decode_auxiliary(gdes, [0xFFFF, 0xFF38])["value"] == -200
    assert decode_auxiliary(gdes, [0, 0])["value"] == 0
    assert decode_auxiliary(gdes, [0x0000, 0x1388])["value"] == 5000
    assert decode_auxiliary(gdes, [0x8000, 0x0000])["value"] == -2147483648
    assert decode_auxiliary(gdes, [0x7FFF, 0xFFFF])["value"] == 2147483647
    low_first = replace(gdes, word_order="low_first")
    assert decode_auxiliary(low_first, [0xFF38, 0xFFFF])["value"] == -200
    scaled = replace(gdes, scale=0.1)
    assert decode_auxiliary(scaled, [0xFFFF, 0xFF38])["value"] == -20.0
    start_time = definitions["legacy_passive_scheduler_start_time"]
    assert decode_auxiliary(start_time, [1, 2])["value"] == 65538
    assert decode_auxiliary(replace(start_time, word_order="low_first"),
                            [1, 2])["value"] == 131073
    assert decode_words([0xFFFF, 0xFF38], "I32") == -200
    assert decode_words([0xFF38, 0xFFFF], "I32", word_order="high_first") == -13041665
    assert decode_words([0xFF38, 0xFFFF], "I32", word_order="low_first") == -200
    with pytest.raises(ValueError, match="word order"):
        decode_words([0, 0], "I32", word_order="reverse")
    assert decode_auxiliary(definitions["reactive_power_setpoint"],
                            [0xFFFF])["value"] == -0.1
    assert decode_auxiliary(definitions["active_export_limit"],
                            [1000])["value"] == 100.0
    assert decode_auxiliary(definitions["power_factor_setpoint"],
                            [100])["value"] == 1.0
    with pytest.raises(ValueError, match="Missing"):
        decode_auxiliary(gdes, [0])

    # Invalid word order and wrong I32 width are rejected by the catalogue loader.
    source = CATALOGUE_PATH.read_text(encoding="utf-8")
    bad_order = tmp_path / "bad_order.toml"
    bad_order.write_text(source.replace(
        'word_order = "high_first"\naccess = "RW"\nfunction_code = 3\nsource = "SOFAR G3 V1.22 row 657',
        'word_order = "reverse"\naccess = "RW"\nfunction_code = 3\nsource = "SOFAR G3 V1.22 row 657', 1))
    with pytest.raises(ValueError, match="unsafe/unsupported"):
        load_auxiliary(bad_order)
    bad_width = tmp_path / "bad_width.toml"
    bad_width.write_text(source.replace(
        'address = 0x1187\ncount = 2', 'address = 0x1187\ncount = 1', 1))
    with pytest.raises(ValueError, match="unsafe/unsupported"):
        load_auxiliary(bad_width)


def test_fixed_plan_allowlist_has_no_write_or_selector_access():
    plan = request_plan_document()
    assert plan["research_only"] is True
    assert plan["function_code"] == 3
    assert plan["writes_permitted"] == 0
    assert plan["application_write_permission"] is False
    assert plan["catalogue"] == EMS_CATALOGUE_ID
    assert plan["catalogue_version"] == EMS_CATALOGUE_VERSION
    pairs = authorized_request_pairs()
    assert (0x1100, 4) in pairs and (0x1180, 4) in pairs
    assert (0x1187, 2) in pairs and (0x1189, 2) in pairs and (0x118B, 2) in pairs
    assert (0x1111, 1) not in pairs
    assert all(address < 0x118D for address, _count in pairs)
    for legacy in ("legacy_passive_manual_gdzup", "legacy_passive_manual_gdzlo",
                   "legacy_passive_scheduler_management_mode"):
        assert legacy in plan["legacy_2021_only_definitions_not_requested"]
    assert len(REVIEWED_REQUESTS) == len(pairs) == 18

    inner = FakeTransport()
    wrapped = EmsAllowlistTransport(inner, pairs)
    assert not hasattr(wrapped, "write_holding_register")
    assert not hasattr(wrapped, "write_multiple_registers")
    assert not hasattr(wrapped, "scan")
    for address, count in pairs:
        assert len(wrapped.read_holding_registers(address, count)) == count
    for address, count in ((0x0480, 62), (0x1111, 1), (0x1186, 1),
                           (0x1187, 6), (0x1104, 2), (0x118D, 2),
                           (0x11A9, 1)):
        with pytest.raises(ValueError, match="outside"):
            wrapped.read_holding_registers(address, count)
    assert sorted(inner.calls) == sorted(pairs)


def test_mask_gating_keeps_unsupported_zero_and_exception_distinct(tmp_path):
    store, transport, clock, snapshot_id, ledger = _run(
        tmp_path,
        responses={
            (0x1100, 4): [0, 0, 0x0003, 0xFFFF],  # 0x1112 bit18 clear
            (0x1180, 4): [0, 0, 0, 0x07FF],       # 0x118B/0x118C clear
            (0x1104, 1): [1],
            (0x1105, 1): [0],                     # successful zero, not unsupported
            (0x1106, 1): [1000],
            (0x1107, 1): [1000],
            (0x1108, 1): [0xFFFF],
            (0x1109, 1): [100],
            (0x110A, 1): [10],
            (0x110B, 1): [50],
            (0x110C, 1): [0xFF38],
            (0x1110, 1): [0],
            (0x1184, 1): [0],                     # zero timeout, not unsupported
            (0x1185, 1): [1],
            (0x1187, 2): [0xFFFF, 0xFF38],        # -200 W
            (0x1189, 2): [0, 20000],              # +20000 W
        })
    expected_calls = [
        (0x1100, 4), (0x1180, 4),
        (0x1104, 1), (0x1105, 1), (0x1106, 1), (0x1107, 1),
        (0x1108, 1), (0x1109, 1), (0x110A, 1), (0x110B, 1),
        (0x110C, 1), (0x1110, 1),
        (0x1184, 1), (0x1185, 1), (0x1187, 2), (0x1189, 2),
    ]
    assert transport.calls == expected_calls
    assert (0x1112, 1) not in transport.calls
    assert (0x118B, 2) not in transport.calls
    assert len(clock.sleeps) == len(expected_calls) - 1
    assert all(value == pytest.approx(0.25) for value in clock.sleeps)
    by_name = {entry["request_name"]: entry for entry in ledger}
    assert by_name["remote_control_mask"]["outcome"] == "success"
    assert by_name["remote_control_mask"]["capability_mask"]["status"] == "mask_valid"
    assert by_name["remote3_mask"]["outcome"] == "success"
    assert by_name["remote_control_mask"]["raw_words"] == [0, 0, 0x0003, 0xFFFF]
    assert by_name["remote3_mask"]["raw_words"] == [0, 0, 0, 0x07FF]
    assert by_name["energy_storage_mode"]["outcome"] == "success"
    assert by_name["energy_storage_mode"]["decoded_candidate"] == 0
    assert by_name["energy_storage_mode"]["interpretation"] == "self_consumption"
    assert by_name["energy_storage_mode"]["capability_mask"]["status"] == "declared_supported"
    assert by_name["power_control_flags"]["outcome"] == "success"
    assert by_name["power_control_flags"]["raw_words"] == [0]
    assert by_name["power_control_flags"]["capability_mask"]["status"] == "declared_supported"
    assert by_name["passive_timeout"]["outcome"] == "success"
    assert by_name["passive_timeout"]["raw_words"] == [0]
    assert by_name["passive_timeout"]["capability_mask"]["status"] == "declared_supported"
    assert by_name["passive_manual_gdes"]["decoded_candidate"] == -200
    assert by_name["passive_manual_gdes"]["decoded_payload"]["fields"][
        "passive_manual_gdes"]["unit"] == "W"
    assert by_name["passive_manual_gdes"]["decoded_payload"]["fields"][
        "passive_manual_gdes"]["word_order"] == "high_first"
    assert by_name["passive_battery_min"]["decoded_candidate"] == 20000
    assert by_name["reactive_power_setpoint"]["decoded_candidate"] == -0.1
    assert by_name["power_factor_setpoint"]["decoded_candidate"] == 1.0
    assert by_name["svg_fixed_reactive_power_setting"]["decoded_candidate"] == -20.0
    for skipped_name in ("timed_control_enable", "passive_battery_max"):
        skipped = by_name[skipped_name]
        assert skipped["outcome"] == "unsupported_by_mask"
        assert skipped["raw_words"] is None
        assert skipped["semantic_qualification"] == "not_requested"
        assert skipped["capability_mask"]["status"] == "declared_unsupported"
    assert by_name["timed_control_enable"]["capability_mask"]["raw_words"] == [
        0, 0, 0x0003, 0xFFFF]
    assert by_name["passive_battery_max"]["capability_mask"]["raw_words"] == [
        0, 0, 0, 0x07FF]
    assert outcome_counts(ledger) == {
        "success": 16, "unsupported_by_mask": 2}
    snap = store.db.execute(
        "SELECT kind,catalogue_id,catalogue_version,decoder_version,"
        "compatibility_status,discovery_status FROM auxiliary_snapshots "
        "WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    assert snap == ("ems_control_diagnostic", EMS_CATALOGUE_ID,
                    EMS_CATALOGUE_VERSION, EMS_DECODER_VERSION,
                    "documented_unverified", "partial")
    raw = store.db.execute(
        "SELECT raw_words_json FROM auxiliary_blocks WHERE snapshot_id=? "
        "AND parameter_id='passive_manual_gdes'", (snapshot_id,)).fetchone()
    assert json.loads(raw[0]) == [0xFFFF, 0xFF38]
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    store.close()
    with pytest.raises(ValueError, match="at least"):
        run_ems_diagnostic(_device(), FakeTransport(), Store(tmp_path / "short.sqlite"),
                           load_ems_catalogue(), clock=clock.monotonic,
                           sleeper=clock.sleep, min_request_interval_s=0.01)


def test_invalid_masks_skip_only_their_block_and_do_not_request_followups(tmp_path):
    store, transport, _clock, _sid, ledger = _run(
        tmp_path,
        responses={
            (0x1100, 4): [0, 0, 0, 0xFFF0],  # self bits clear -> capability unknown
            (0x1180, 4): ALL_REMOTE3_MASK,
            (0x1184, 1): [0],
            (0x1185, 1): [0],
            (0x1187, 2): [0, 0],
            (0x1189, 2): [0, 0],
            (0x118B, 2): [0, 0],
        })
    assert transport.calls == [
        (0x1100, 4), (0x1180, 4), (0x1184, 1), (0x1185, 1),
        (0x1187, 2), (0x1189, 2), (0x118B, 2)]
    by_name = {entry["request_name"]: entry for entry in ledger}
    assert by_name["remote_control_mask"]["outcome"] == "success"
    assert by_name["remote_control_mask"]["capability_mask"]["status"] == (
        "mask_invalid_self_bits_clear")
    for name in ("remote_on_off_control", "power_control_flags",
                 "active_export_limit", "active_import_limit",
                 "reactive_power_setpoint", "power_factor_setpoint",
                 "active_power_limit_speed", "reactive_power_response_time",
                 "svg_fixed_reactive_power_setting", "energy_storage_mode",
                 "timed_control_enable"):
        assert by_name[name]["outcome"] == "capability_unknown"
        assert by_name[name]["raw_words"] is None
    assert all(by_name[name]["outcome"] == "success" for name in (
        "passive_timeout", "passive_timeout_action", "passive_manual_gdes",
        "passive_battery_min", "passive_battery_max"))
    store.close()

    # A failed mask read makes its follow-ups mask_unavailable; the other block
    # still runs. No mask request is retried.
    store2, transport2, _clock2, _sid2, ledger2 = _run(
        tmp_path / "unavailable",
        responses={(0x1180, 4): ALL_REMOTE3_MASK,
                   (0x1184, 1): [0], (0x1185, 1): [0],
                   (0x1187, 2): [0, 0], (0x1189, 2): [0, 0],
                   (0x118B, 2): [0, 0]},
        errors={(0x1100, 4): [TimeoutError("mask read timed out")]})
    assert transport2.calls == [
        (0x1100, 4), (0x1180, 4), (0x1184, 1), (0x1185, 1),
        (0x1187, 2), (0x1189, 2), (0x118B, 2)]
    by_name2 = {entry["request_name"]: entry for entry in ledger2}
    assert by_name2["remote_control_mask"]["outcome"] == "communication_error"
    assert by_name2["remote_control_mask"]["modbus_exception"] is None
    assert by_name2["remote_on_off_control"]["outcome"] == "mask_unavailable"
    assert by_name2["remote_on_off_control"]["capability_mask"][
        "mask_read_outcome"] == "communication_error"
    assert by_name2["passive_manual_gdes"]["outcome"] == "success"
    store2.close()


def test_modbus_exception_communication_failure_and_malformed_are_preserved(tmp_path):
    store, transport, _clock, snapshot_id, ledger = _run(
        tmp_path,
        responses={
            (0x1100, 4): ALL_REMOTE1_MASK,
            (0x1180, 4): ALL_REMOTE3_MASK,
            (0x1189, 2): [0],  # malformed: 1 word for a 2-word I32
            (0x1104, 1): [1],
            (0x1110, 1): [3],
        },
        errors={
            (0x1105, 1): [TransportModbusExceptionError(
                "illegal data address", exception_code=2)],
            (0x1107, 1): [TimeoutError("transient timeout")],
            (0x1109, 1): [TransportConfigurationError(
                "Register interval is outside the authorized allowlist")],
            (0x1187, 2): [ConnectionError("link lost")],
        })
    # Every fixed request is made at most once: no retry on exception or
    # transient communication failure.
    assert transport.calls.count((0x1105, 1)) == 1
    assert transport.calls.count((0x1107, 1)) == 1
    assert transport.calls.count((0x1187, 2)) == 1
    assert len(transport.calls) == 18
    by_name = {entry["request_name"]: entry for entry in ledger}
    exception_entry = by_name["power_control_flags"]
    assert exception_entry["outcome"] == "modbus_exception"
    assert exception_entry["modbus_exception_code"] == 2
    assert exception_entry["raw_words"] is None
    assert "decoded_payload" not in exception_entry
    assert exception_entry["error"].startswith("TransportModbusExceptionError")
    comm_entry = by_name["active_import_limit"]
    assert comm_entry["outcome"] == "communication_error"
    assert comm_entry["modbus_exception"] is None
    assert comm_entry["modbus_exception_code"] is None
    assert comm_entry["raw_words"] is None
    assert comm_entry["error"] == "TimeoutError: transient timeout"
    assert comm_entry["transport_error_category"] == "timeout"
    config_entry = by_name["power_factor_setpoint"]
    assert config_entry["outcome"] == "transport_error"
    assert config_entry["transport_error_category"] == "configuration_error"
    assert config_entry["modbus_exception"] is None
    assert config_entry["raw_words"] is None
    malformed = by_name["passive_battery_min"]
    assert malformed["outcome"] == "malformed_response"
    assert malformed["raw_words"] == [0]
    assert malformed["error"] == "Expected 2 words, received 1"
    assert "decoded_payload" not in malformed
    raw = store.db.execute(
        "SELECT raw_words_json, outcome, decode_outcome FROM auxiliary_blocks "
        "WHERE snapshot_id=? AND parameter_id='passive_battery_min'",
        (snapshot_id,)).fetchone()
    assert raw == ("[0]", "malformed_response", "not_run")
    gdes_entry = by_name["passive_manual_gdes"]
    assert gdes_entry["outcome"] == "communication_error"
    assert gdes_entry["raw_words"] is None
    assert gdes_entry["error"] == "ConnectionError: link lost"
    assert by_name["remote_on_off_control"]["outcome"] == "success"
    assert by_name["energy_storage_mode"]["outcome"] == "success"
    assert by_name["energy_storage_mode"]["decoded_candidate"] == 3
    assert by_name["energy_storage_mode"]["interpretation"] == "passive"
    assert outcome_counts(ledger) == {
        "communication_error": 2, "malformed_response": 1,
        "modbus_exception": 1, "success": 13, "transport_error": 1}
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_tool_main_writes_private_ledger_and_separate_database(tmp_path, capsys,
                                                               monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "ems_diagnostic_tool", ROOT / "tools/ems_diagnostic.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    operational = tmp_path / "operational.sqlite"
    diagnostic = tmp_path / "diagnostic.sqlite"
    ledger_path = tmp_path / "ledger.json"
    config = tmp_path / "config.toml"
    config.write_text(f'''database = "{operational}"
catalogue = "registers/sofar_hyd_g3.toml"
retention_hours = 6
[[devices]]
id = "inverter_ems_test"
name = "EMS research test"
transport = "solarman_v5"
address = "192.0.2.55"
port = 8899
logger_serial = 123456
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
''')
    fake = FakeTransport(responses={
        (0x1100, 4): ALL_REMOTE1_MASK,
        (0x1180, 4): ALL_REMOTE3_MASK,
        (0x1105, 1): [0],
        (0x1110, 1): [0],
        (0x1184, 1): [0],
        (0x1185, 1): [0],
        (0x1187, 2): [0, 100],
        (0x1189, 2): [0xFFFF, 0xFF38],
        (0x118B, 2): [0, 20000],
    })
    monkeypatch.setattr(module, "_transport", lambda _device: fake)
    result = module.main([
        "--config", str(config), "--confirm-exclusive-ownership",
        "--database", str(diagnostic), "--ledger", str(ledger_path),
        "--min-request-interval-s", "0.05"])
    assert result == 0
    assert fake.disconnected is True
    assert fake.calls[:2] == [(0x1100, 4), (0x1180, 4)]
    assert len(fake.calls) == 18
    assert not operational.exists()
    assert diagnostic.exists()
    document = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert document["research_only"] is True
    assert document["function_code"] == 3
    assert document["writes_permitted"] == 0
    assert document["application_write_permission"] is False
    assert document["catalogue"] == EMS_CATALOGUE_ID
    assert document["catalogue_version"] == EMS_CATALOGUE_VERSION
    assert document["decoder_version"] == EMS_DECODER_VERSION
    assert len(document["devices"]) == 1
    device_doc = document["devices"][0]
    assert device_doc["device_id"] == "inverter_ems_test"
    assert device_doc["outcome_counts"] == {"success": 18}
    assert len(device_doc["ledger"]) == 18
    assert all(entry["function_code"] == 3 for entry in device_doc["ledger"])
    assert all(entry["outcome"] == "success" for entry in device_doc["ledger"])
    gdes = next(entry for entry in device_doc["ledger"]
                if entry["request_name"] == "passive_manual_gdes")
    assert gdes["raw_words"] == [0, 100]
    assert gdes["decoded_candidate"] == 100
    blo = next(entry for entry in device_doc["ledger"]
               if entry["request_name"] == "passive_battery_min")
    assert blo["raw_words"] == [0xFFFF, 0xFF38]
    assert blo["decoded_candidate"] == -200
    assert "token" not in ledger_path.read_text(encoding="utf-8").lower()
    out = capsys.readouterr().out
    assert "inverter_ems_test snapshot" in out
    assert "success" in out

    # The operational database is refused before any ownership/transport/DB access.
    called = []
    monkeypatch.setattr(module, "_transport",
                        lambda _device: called.append(True) or fake)
    refusal_db = tmp_path / "refused.sqlite"
    assert module.main([
        "--config", str(config), "--confirm-exclusive-ownership",
        "--database", str(operational)]) == 2
    assert called == []
    assert not refusal_db.exists()
    assert "operational database" in capsys.readouterr().err

    # --plan-only works offline without config/ownership confirmation.
    assert module.main(["--plan-only"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["writes_permitted"] == 0
    assert plan["application_write_permission"] is False
    assert len(plan["requests"]) == 18


def test_tool_refuses_when_local_service_owns_channel_and_requires_confirmation(
        tmp_path, capsys, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "ems_diagnostic_owned", ROOT / "tools/ems_diagnostic.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    database = tmp_path / "operational.sqlite"
    diagnostic = tmp_path / "owned.sqlite"
    config = tmp_path / "config.toml"
    config.write_text(f'''database = "{database}"
catalogue = "registers/sofar_hyd_g3.toml"
retention_hours = 6
[[devices]]
id = "inverter_ems_owned"
name = "EMS owned test"
transport = "solarman_v5"
address = "192.0.2.56"
port = 8899
logger_serial = 987654321
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
''')
    device = get_device(load_settings(config), "inverter_ems_owned")
    called = []
    monkeypatch.setattr(module, "_transport",
                        lambda _device: called.append(True) or None)
    with ServiceOwnership([device]):
        result = module.main([
            "--config", str(config), "--confirm-exclusive-ownership",
            "--database", str(diagnostic)])
    assert result == 2
    assert called == []
    assert not diagnostic.exists()
    err = capsys.readouterr().err
    assert "cannot start" in err
    assert "No physical request was issued" in err
    assert "Traceback" not in err
    with pytest.raises(SystemExit) as exc:
        module.main(["--config", str(config),
                     "--database", str(diagnostic)])
    assert exc.value.code == 2
    assert "confirm" in capsys.readouterr().err


def test_remote_rtu_gateway_compatibility_and_zero_writes(tmp_path):
    from test_remote_rtu import (GatewayAllowInterval, GatewaySerial,
                                 SerialFactory, _channel, running_gateway)
    token = "ems-test-gateway-token"
    channel = _channel(
        path=f"/dev/fake-ems-{uuid.uuid4().hex}",
        allowlist=(
            GatewayAllowInterval(1, 0x1100, 4),
            GatewayAllowInterval(1, 0x1104, 15),
            GatewayAllowInterval(1, 0x1180, 4),
            GatewayAllowInterval(1, 0x1184, 9),
        ))
    words = {}
    for address in range(0x1100, 0x1104):
        words[address] = 0xFFFF
    for address in range(0x1180, 0x1184):
        words[address] = 0xFFFF
    words.update({0x1104: 1, 0x1105: 0, 0x1110: 0,
                  0x1184: 0, 0x1185: 1,
                  0x1187: 0xFFFF, 0x1188: 0xFF38,
                  0x1189: 0, 0x118A: 20000,
                  0x118B: 0, 0x118C: 20000})
    serial = GatewaySerial(words=words)
    serial_factory = SerialFactory(serial=serial)
    with running_gateway(tmp_path, channels={"inverter_1": channel},
                         token=token, serial_factories={"inverter_1": serial_factory}) as gateway:
        base = _device()
        device = replace(
            base, id="inverter_remote_ems", transport="remote_rtu",
            address="127.0.0.1", port=gateway["port"],
            gateway_channel="inverter_1", slave_id=1,
            use_tls=False, token_file=str(gateway["token_path"]),
            network_timeout_s=4.0, interfaces=(), active_interface=None)
        assert supported_transport_ids() == (
            "solarman_v5", "modbus_rtu", "remote_rtu")
        transport = build_transport(device)
        store = Store(tmp_path / "remote-ems.sqlite")
        try:
            snapshot_id, ledger = run_ems_diagnostic(
                device, transport, store, load_ems_catalogue(),
                clock=lambda: 0.0, sleeper=lambda _seconds: None,
                min_request_interval_s=0.05)
        finally:
            transport.disconnect()
        assert len(ledger) == 18
        assert all(entry["outcome"] == "success" for entry in ledger)
        by_name = {entry["request_name"]: entry for entry in ledger}
        assert by_name["passive_manual_gdes"]["decoded_candidate"] == -200
        assert by_name["passive_battery_min"]["decoded_candidate"] == 20000
        assert by_name["passive_battery_max"]["decoded_candidate"] == 20000
        # Gateway serial observed FC03 requests only; no write frame was sent.
        assert len(serial.writes) == 18
        assert all(len(frame) >= 8 and frame[1] == 0x03 for frame in serial.writes)
        store.close()
