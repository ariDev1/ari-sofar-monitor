"""Synthetic-only checks for the bounded targeted regulation research probe.

No test opens a socket or contacts a device. All transports and databases are
local temp/fake objects.
"""
import importlib.util
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.devices import get_device, load_settings
from ari_sofar.measurements import BlockResult
from ari_sofar.regulation_research import (
    EXPLICIT_MASK_EXCEPTION_ADDRESSES, PLAN_NAMES, ProbeAllowlistTransport,
    authorized_request_pairs, load_research_catalogue, run_device_probe,
    validate_research_catalogue)
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership

ROOT = Path(__file__).parents[1]
CANDIDATE6 = ROOT / "registers/sofar_g3_aux_122_candidate6.toml"
CANDIDATE7 = ROOT / "registers/sofar_g3_aux_122_candidate7.toml"


class FakeTransport:
    """Records FC03 requests only; no writes or network access exist."""

    def __init__(self, responses=None, errors=None):
        self.calls = []
        self.responses = dict(responses or {})
        self.errors = {key: list(values) if isinstance(values, list) else [values]
                       for key, values in (errors or {}).items()}

    def read_holding_registers(self, address, count):
        key = (address, count)
        self.calls.append(key)
        if key in self.errors and self.errors[key]:
            raise self.errors[key].pop(0)
        value = self.responses.get(key, [0] * count)
        return list(value)

    def disconnect(self):
        pass

    def write_holding_register(self, *_args, **_kwargs):
        raise AssertionError("register writes are forbidden")


def seed_mask(store, device_id, name, address, words):
    at = datetime.now(timezone.utc)
    sid = f"mask-{device_id}-{name}"
    store.begin_auxiliary(sid, device_id, "device_metadata", at.isoformat(),
                          "sofar_g3_aux_122_research", "0.4.0-candidate4",
                          "test-decoder", status="completed")
    store.add_auxiliary_block(sid, name, BlockResult(
        name, address, 4, at, at, 1, tuple(words), "success"))
    store.finish_auxiliary(sid, at.isoformat(), status="completed")


def seed_standard_masks(store, device_id, *, basic=None, battery=None, remote=None):
    seed_mask(store, device_id, "config_basic_mask", 0x1000,
              basic or (16895, 25598, 30, 65535))
    seed_mask(store, device_id, "config_battery_mask", 0x1040,
              battery or (0, 4, 2047, 65535))
    seed_mask(store, device_id, "remote_control_mask", 0x1100,
              remote or (15, 65535, 65535, 4095))


def test_candidate7_extends_candidate6_with_only_the_targeted_definitions():
    candidate6 = load_auxiliary(CANDIDATE6)
    candidate7 = load_research_catalogue(CANDIDATE7)
    assert candidate7.version == "0.6.0-candidate7"
    assert candidate7.definitions[:len(candidate6.definitions)] == candidate6.definitions
    new = {d.id: d for d in candidate7.definitions[len(candidate6.definitions):]}
    assert set(new) == {
        "eps_control", "input_type_channel0_config",
        "input_type_channel1_config", "input_type_channel2_config",
        "input_type_channel3_config", "pcc_input_power_control",
        "pcc_input_limit_power", "core1_capability_mask", "country_code",
        "safety_version"}
    assert (new["pcc_input_limit_power"].address, new["pcc_input_limit_power"].scale,
            new["pcc_input_limit_power"].unit) == (0x106B, 100, "W")
    assert new["pcc_input_power_control"].enum == {
        0: "purchase_power_limit_disabled", 1: "purchase_power_limit_enabled"}
    assert new["eps_control"].enum[2] == "emergency_power_supply_enabled_cold_start"
    assert load_auxiliary(CANDIDATE7).version == "0.6.0-candidate7"
    validate_research_catalogue(candidate7)
    assert EXPLICIT_MASK_EXCEPTION_ADDRESSES == frozenset(
        {0x1060, 0x1069, 0x106A, 0x106B})


def test_allowlist_is_exact_and_exposes_no_write_method():
    inner = FakeTransport()
    wrapped = ProbeAllowlistTransport(inner, authorized_request_pairs())
    assert not hasattr(wrapped, "write_holding_register")
    assert not hasattr(wrapped, "write_multiple_holding_registers")
    assert wrapped.read_holding_registers(0x1069, 3) == [0, 0, 0]
    for address, count in ((0x0480, 62), (0x1069, 2), (0x1060, 2),
                           (0x2004, 2), (0x1012, 4)):
        with pytest.raises(ValueError, match="outside"):
            wrapped.read_holding_registers(address, count)
    assert inner.calls == [(0x1069, 3)]
    assert (0x1069, 3) in authorized_request_pairs()
    assert (0x1069, 1) in authorized_request_pairs(("pcc_regulation",))
    assert (0x2000, 4) in authorized_request_pairs(("country_profile",))


def test_pcc_power_group_success_records_raw_mask_and_signed_fields(tmp_path):
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    store = Store(tmp_path / "group.sqlite")
    seed_standard_masks(store, device.id)
    transport = FakeTransport(responses={(0x1069, 3): [0xFFFF, 1, 500]})
    snapshot_id, ledger = run_device_probe(
        device, transport, store, load_research_catalogue(CANDIDATE7),
        plans=("pcc_regulation",))
    assert transport.calls == [(0x1069, 3)]
    assert len(ledger) == 1
    entry = ledger[0]
    assert entry["outcome"] == "success"
    assert entry["raw_words"] == [65535, 1, 500]
    assert entry["capability_mask"]["status"] == "declared_unsupported"
    assert entry["capability_mask"]["raw_words"] == [0, 4, 2047, 65535]
    assert entry["capability_mask"]["exception_authorized"] is True
    assert entry["capability_mask"]["exception_applied"] is True
    fields = entry["decoded_payload"]["fields"]
    assert fields["pcc_power_deviation"]["decoded_candidate"] == -1
    assert fields["pcc_input_power_control"]["decoded_candidate"] == 1
    assert fields["pcc_input_power_control"]["interpretation"] == (
        "purchase_power_limit_enabled")
    assert fields["pcc_input_limit_power"]["decoded_candidate"] == 50000
    assert fields["pcc_power_deviation"]["capability_status"] == "declared_unsupported"
    assert fields["pcc_power_deviation"]["exception_applied"] is True
    row = store.db.execute(
        "SELECT raw_words_json FROM auxiliary_blocks WHERE snapshot_id=?",
        (snapshot_id,)).fetchone()
    assert json.loads(row[0]) == [65535, 1, 500]
    values = store.db.execute(
        "SELECT value_json,semantic_status FROM auxiliary_values v "
        "JOIN auxiliary_blocks b ON b.block_id=v.block_id WHERE b.snapshot_id=?",
        (snapshot_id,)).fetchone()
    payload = json.loads(values[0])
    assert payload["exception_to_mask_restriction"] is True
    assert values[1] == "documented_unverified"
    snap = store.db.execute(
        "SELECT kind,catalogue_version,decoder_version,discovery_status "
        "FROM auxiliary_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
    assert snap == ("targeted_regulation_research", "0.6.0-candidate7",
                    "ari-sofar-targeted-research/0.1.0", "completed")
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    store.close()


def test_grouped_exception_falls_back_once_per_address_without_retry(tmp_path):
    class IllegalException(Exception):
        pass

    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    store = Store(tmp_path / "fallback.sqlite")
    seed_standard_masks(store, device.id)
    failing = IllegalException("V5 Modbus EXCEPTION: IllegalAddress")
    transport = FakeTransport(
        responses={(0x106A, 1): [0], (0x106B, 1): [100]},
        errors={(0x1069, 3): failing,
                (0x1069, 1): IllegalException("V5 Modbus EXCEPTION: IllegalAddress")})
    snapshot_id, ledger = run_device_probe(
        device, transport, store, load_research_catalogue(CANDIDATE7),
        plans=("pcc_regulation",))
    assert transport.calls == [
        (0x1069, 3), (0x1069, 1), (0x106A, 1), (0x106B, 1)]
    assert [entry["outcome"] for entry in ledger] == [
        "communication_error", "communication_error", "success", "success"]
    assert ledger[0]["modbus_exception"] == "V5 Modbus EXCEPTION: IllegalAddress"
    assert ledger[0]["modbus_exception_code"] == 2
    assert ledger[1]["modbus_exception_code"] == 2
    # Every individual fallback was attempted exactly once; none retried.
    assert transport.calls.count((0x1069, 1)) == 1
    assert transport.calls.count((0x106A, 1)) == 1
    assert transport.calls.count((0x106B, 1)) == 1
    fields = ledger[3]["decoded_payload"]["fields"]
    assert fields["pcc_input_limit_power"]["decoded_candidate"] == 10000
    assert ledger[3]["capability_mask"]["exception_applied"] is True
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_transient_failure_retries_at_most_once(tmp_path):
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    store = Store(tmp_path / "retry.sqlite")
    seed_standard_masks(store, device.id)
    transport = FakeTransport(
        responses={(0x1029, 1): [1]},
        errors={(0x1029, 1): [TimeoutError("transient timeout")]})
    snapshot_id, ledger = run_device_probe(
        device, transport, store, load_research_catalogue(CANDIDATE7), plans=("eps",))
    assert transport.calls == [(0x1029, 1), (0x1029, 1)]
    assert [entry["attempt"] for entry in ledger] == [1, 2]
    assert [entry["outcome"] for entry in ledger] == [
        "communication_error", "success"]
    assert ledger[0]["modbus_exception"] is None
    assert ledger[0]["parameter_id"] == "eps_control"
    assert ledger[1]["parameter_id"] == "eps_control_retry1"
    assert ledger[1]["decoded_payload"]["fields"]["eps_control"][
        "interpretation"] == "emergency_power_supply_enabled_no_cold_start"
    # A second consecutive transient failure is not retried a third time.
    store2 = Store(tmp_path / "retry2.sqlite")
    seed_standard_masks(store2, device.id)
    transport2 = FakeTransport(errors={(0x1029, 1): [
        TimeoutError("first"), TimeoutError("second")]})
    _, ledger2 = run_device_probe(
        device, transport2, store2, load_research_catalogue(CANDIDATE7), plans=("eps",))
    assert transport2.calls == [(0x1029, 1), (0x1029, 1)]
    assert [entry["outcome"] for entry in ledger2] == [
        "communication_error", "communication_error"]
    store.close()
    store2.close()


def test_input_channels_read_contiguous_when_supported_else_only_supported(tmp_path):
    catalogue = load_research_catalogue(CANDIDATE7)
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    store = Store(tmp_path / "ari-input.sqlite")
    # ARI mask supports 0x1011-0x1014 (word 2 bits 1..4 = 0x001E).
    seed_standard_masks(store, device.id, basic=(16895, 25598, 30, 65535))
    transport = FakeTransport(responses={(0x1011, 4): [1, 0, 129, 0]})
    _, ledger = run_device_probe(
        device, transport, store, catalogue, plans=("input_channels",))
    assert transport.calls == [(0x1011, 4)]
    fields = ledger[0]["decoded_payload"]["fields"]
    assert fields["input_type_channel0_config"]["decoded_candidate"] == 1
    assert fields["input_type_channel1_config"]["decoded_candidate"] == 0
    assert fields["input_type_channel2_config"]["decoded_candidate"] == 129
    assert fields["input_type_channel3_config"]["decoded_candidate"] == 0
    assert ledger[0]["capability_mask"]["status"] == "declared_supported"
    store.close()

    labor = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    store2 = Store(tmp_path / "labor-input.sqlite")
    # Labor mask has 0x1012 clear (word 2 = 0x001A); no new exception allowed.
    seed_standard_masks(store2, labor.id, basic=(16895, 25598, 26, 65535))
    transport2 = FakeTransport(responses={
        (0x1011, 1): [1], (0x1013, 1): [129], (0x1014, 1): [0]})
    _, ledger2 = run_device_probe(
        labor, transport2, store2, catalogue, plans=("input_channels",))
    assert transport2.calls == [(0x1011, 1), (0x1013, 1), (0x1014, 1)]
    assert (0x1012, 1) not in transport2.calls
    skipped = [e for e in ledger2 if e["outcome"] == "unsupported_by_mask"]
    assert len(skipped) == 1
    assert skipped[0]["request_name"] == "input_type_channel1_config"
    assert skipped[0]["capability_mask"]["status"] == "declared_unsupported"
    assert skipped[0]["capability_mask"]["raw_words"] == [16895, 25598, 26, 65535]
    store2.close()


def test_pcc_source_reacquires_1060_exception_and_gates_1062(tmp_path):
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    store = Store(tmp_path / "pcc.sqlite")
    seed_standard_masks(store, device.id)
    transport = FakeTransport(responses={(0x1060, 1): [1], (0x1062, 1): [40]})
    _, ledger = run_device_probe(
        device, transport, store, load_research_catalogue(CANDIDATE7),
        plans=("pcc_source",))
    assert transport.calls == [(0x1060, 1), (0x1062, 1)]
    by_name = {e["request_name"]: e for e in ledger}
    assert by_name["pcc_measurement_source_mode"]["capability_mask"][
        "exception_applied"] is True
    assert by_name["pcc_measurement_source_mode"]["capability_mask"][
        "status"] == "declared_unsupported"
    assert by_name["pcc_measurement_source_mode"]["decoded_payload"]["fields"][
        "pcc_measurement_source_mode"]["decoded_candidate"] == 1
    assert by_name["ct_ratio"]["capability_mask"]["status"] == "declared_supported"
    assert by_name["ct_ratio"]["capability_mask"]["exception_applied"] is False
    assert by_name["ct_ratio"]["decoded_payload"]["fields"][
        "ct_ratio"]["decoded_candidate"] == 40
    store.close()


def test_country_profile_mask_gates_followups_and_invalid_mask_skips(tmp_path):
    catalogue = load_research_catalogue(CANDIDATE7)
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    store = Store(tmp_path / "country.sqlite")
    # Self bits 0..3 and 0x2004/0x2005 bits 4..5 all set in low word.
    transport = FakeTransport(responses={
        (0x2000, 4): [0, 0, 0, 0x003F], (0x2004, 1): [7],
        (0x2005, 1): [42]})
    _, ledger = run_device_probe(
        device, transport, store, catalogue, plans=("country_profile",))
    assert transport.calls == [(0x2000, 4), (0x2004, 1), (0x2005, 1)]
    assert ledger[0]["decoded_payload"]["fields"]["core1_capability_mask"][
        "decoded_candidate"] == "0x000000000000003F"
    fields = ledger[1]["decoded_payload"]["fields"]
    assert fields["country_code"]["raw_words"] == [7]
    assert fields["country_code"]["decoded_candidate"] == 7
    assert fields["country_code"]["semantic_status"] == "documented_unverified"
    assert ledger[2]["decoded_payload"]["fields"]["safety_version"][
        "decoded_candidate"] == 42
    store.close()

    # Invalid mask: self-bits clear, followup fields not requested.
    store2 = Store(tmp_path / "country-invalid.sqlite")
    transport2 = FakeTransport(responses={(0x2000, 4): [0, 0, 0, 0x0030]})
    _, ledger2 = run_device_probe(
        device, transport2, store2, catalogue, plans=("country_profile",))
    assert transport2.calls == [(0x2000, 4)]
    assert [e["outcome"] for e in ledger2] == [
        "success", "capability_unknown", "capability_unknown"]
    store2.close()

    # Valid mask but country/safety bits clear: no followup request.
    store3 = Store(tmp_path / "country-unsupported.sqlite")
    transport3 = FakeTransport(responses={(0x2000, 4): [0, 0, 0, 0x000F]})
    _, ledger3 = run_device_probe(
        device, transport3, store3, catalogue, plans=("country_profile",))
    assert transport3.calls == [(0x2000, 4)]
    assert [e["outcome"] for e in ledger3] == [
        "success", "unsupported_by_mask", "unsupported_by_mask"]
    store3.close()


def test_regulation_refresh_uses_existing_reviewed_definitions_and_masks(tmp_path):
    device = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    store = Store(tmp_path / "refresh.sqlite")
    seed_standard_masks(store, device.id)
    transport = FakeTransport()
    _, ledger = run_device_probe(
        device, transport, store, load_research_catalogue(CANDIDATE7),
        plans=("regulation_refresh",))
    expected = [
        (0x1023, 1), (0x1024, 1), (0x1035, 1), (0x1038, 1),
        (0x1046, 1), (0x104B, 1), (0x104C, 1), (0x104D, 1), (0x104E, 1),
        (0x1105, 1), (0x1106, 1), (0x1107, 1), (0x1108, 1), (0x1109, 1),
        (0x1110, 1)]
    assert transport.calls == expected
    assert len(ledger) == 15
    assert all(e["outcome"] == "success" for e in ledger)
    assert all(e["function_code"] == 3 for e in ledger)
    assert all(e["capability_mask"]["status"] == "declared_supported"
               for e in ledger)
    store.close()

    # Missing stored mask evidence means no physical request for masked items.
    store2 = Store(tmp_path / "no-mask.sqlite")
    transport2 = FakeTransport()
    _, ledger2 = run_device_probe(
        device, transport2, store2, load_research_catalogue(CANDIDATE7),
        plans=("regulation_refresh",))
    assert transport2.calls == []
    assert all(e["outcome"] in ("mask_unavailable", "unsupported_by_mask",
                                "capability_unknown")
               for e in ledger2)
    store2.close()


def test_tool_refuses_when_local_service_owns_logger(tmp_path, capsys, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "regulation_probe_tool", ROOT / "tools/regulation_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    database = tmp_path / "owned.sqlite"
    config = tmp_path / "config.toml"
    config.write_text(f'''database = "{database}"
catalogue = "registers/sofar_hyd_g3.toml"
retention_hours = 6
[[devices]]
id = "inverter_research_test"
name = "Research test"
logger_serial = 987654321
transport = "solarman_v5"
address = "192.0.2.55"
port = 8899
slave_id = 1
poll_interval = 1.0
enabled = true
catalogue = "sofar_hyd_g3"
''')
    device = get_device(load_settings(config), "inverter_research_test")
    called = []
    monkeypatch.setattr(module, "_transport",
                        lambda _device: called.append(True) or None)
    with ServiceOwnership([device]):
        result = module.main(["--config", str(config),
                              "--confirm-exclusive-ownership"])
    assert result == 2
    assert called == []
    assert not database.exists()
    err = capsys.readouterr().err
    assert "cannot start" in err
    assert "No physical request was issued" in err
    assert "Traceback" not in err


def test_tool_requires_ownership_confirmation(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location(
        "regulation_probe_tool_confirm", ROOT / "tools/regulation_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(SystemExit) as exc:
        module.main(["--config", str(tmp_path / "missing.toml")])
    assert exc.value.code == 2
    assert "confirm" in capsys.readouterr().err
