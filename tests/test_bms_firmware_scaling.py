"""Firmware-specific BMS realtime scaling and Labor PCU attribution evidence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from ari_sofar.bms_telemetry import (
    BMS_SCALING_DECODER_VERSION,
    decode_field_value,
    field_metadata,
    raw_integer,
    resolve_profile,
    scale_for_field,
)
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device
from ari_sofar.diagnostics import (
    DiagnosticsJob,
    decode_diagnostic_block,
    load_diagnostic_catalogue,
)
from ari_sofar.local_acquisition.recorder import decode_block_fields
from ari_sofar.web.energy_balance import extract_pcu_modules
from ari_sofar.web.routes import _apply_bms_firmware_scaling
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import FakeClock, FakeReadTransport, _owner

ROOT = Path(__file__).parents[1]
LABOR_RAW = [983, 526, 60, 23, 99, 100, 0, 0]


def _device(firmware, protocol):
    return SimpleNamespace(firmware=firmware, protocol_version=protocol)


def test_verified_firmware_profiles_differ_by_arm_response_builder():
    ari = resolve_profile("V120005", "01.36")
    labor = resolve_profile("V112351", "01.08")
    assert ari["profile"] == "V120005"
    assert labor["profile"] == "V112351"
    assert ari["scaling_status"] == "firmware_verified_static"
    assert labor["scaling_status"] == "firmware_verified_static"
    assert ari["scales"] == {
        "bms_realtime_capacity": 1.0,
        "bms_total_voltage": 0.1,
        "bms_total_current": 0.1,
        "bms_cell_average_temperature": 0.1,
        "bms_soc": 1.0,
        "bms_soh": 1.0,
    }
    assert labor["scales"] == {
        "bms_realtime_capacity": 0.1,
        "bms_total_voltage": 0.1,
        "bms_total_current": 0.01,
        "bms_cell_average_temperature": 1.0,
        "bms_soc": 1.0,
        "bms_soh": 1.0,
    }
    assert ari["capacity_unit_status"] == "unresolved"
    assert labor["current_sign_status"] == "unresolved"
    unknown = resolve_profile(None, None)
    assert unknown["profile"] is None
    assert unknown["scaling_status"] == "documented_default_firmware_unverified"
    assert unknown["scales"]["bms_cell_average_temperature"] == 0.1
    assert unknown["scales"]["bms_total_current"] == 0.1
    # Protocol-only resolution also stays explicit and never invents a profile.
    assert resolve_profile(None, "01.08")["profile"] == "V112351"


def test_labor_raw_words_decode_to_physical_values_with_raw_evidence_preserved():
    assert raw_integer("bms_realtime_capacity", LABOR_RAW) == 983
    assert raw_integer("bms_total_current", LABOR_RAW) == 60
    assert decode_field_value(
        "bms_realtime_capacity", LABOR_RAW, "V112351", "01.08") == pytest.approx(
            98.3)
    assert decode_field_value(
        "bms_total_voltage", LABOR_RAW, "V112351", "01.08") == pytest.approx(
            52.6)
    assert decode_field_value(
        "bms_total_current", LABOR_RAW, "V112351", "01.08") == pytest.approx(
            0.6)
    assert decode_field_value(
        "bms_cell_average_temperature", LABOR_RAW, "V112351", "01.08") == \
        pytest.approx(23.0)
    assert decode_field_value(
        "bms_soc", LABOR_RAW, "V112351", "01.08") == 99
    assert decode_field_value(
        "bms_soh", LABOR_RAW, "V112351", "01.08") == 100
    assert scale_for_field(
        "bms_total_current", "V112351", "01.08") == 0.01
    meta = field_metadata(
        "bms_realtime_capacity", "V112351", "01.08")
    assert meta["firmware_scaling_profile"] == "V112351"
    assert meta["capacity_unit_status"] == "unresolved"
    assert meta["firmware_scale"] == 0.1


def test_diagnostics_decoder_uses_device_firmware_scaling_and_keeps_raw_word():
    job = DiagnosticsJob(load_diagnostic_catalogue(
        ROOT / "registers/sofar_g3_aux_122_candidate6.toml"),
        plan_names=("bms",))
    block = next(block for block in job.plan_by_name["bms"].blocks
                 if block.name == "bms_realtime")
    labor = decode_diagnostic_block(
        block, job.definitions, LABOR_RAW,
        firmware="V112351", protocol_version="01.08")
    fields = labor["fields"]
    assert fields["bms_realtime_capacity"]["value"] == pytest.approx(98.3)
    assert fields["bms_realtime_capacity"]["raw_words"] == [983]
    assert fields["bms_realtime_capacity"]["raw_integer"] == 983
    assert fields["bms_realtime_capacity"]["unit"] == "unresolved"
    assert fields["bms_realtime_capacity"]["unit_status"] == "unresolved"
    assert fields["bms_realtime_capacity"]["firmware_scaling_profile"] == \
        "V112351"
    assert fields["bms_total_current"]["value"] == pytest.approx(0.6)
    assert fields["bms_total_current"]["firmware_scale"] == 0.01
    assert fields["bms_total_current"]["sign_status"] == "unresolved"
    assert fields["bms_cell_average_temperature"]["value"] == \
        pytest.approx(23.0)
    assert fields["bms_cell_average_temperature"]["raw_words"] == [23]
    ari = decode_diagnostic_block(
        block, job.definitions, [96, 530, 6, 70, 97, 100, 0, 0],
        firmware="V120005", protocol_version="01.36")
    ari_fields = ari["fields"]
    assert ari_fields["bms_realtime_capacity"]["value"] == 96
    assert ari_fields["bms_total_current"]["value"] == pytest.approx(0.6)
    assert ari_fields["bms_cell_average_temperature"]["value"] == \
        pytest.approx(7.0)


def test_local_recorder_and_snapshot_projection_apply_firmware_scaling():
    decoded = decode_block_fields(
        "bms_realtime", LABOR_RAW, catalogue_id="sofar_hyd_g3_v06",
        catalogue_version="0.6.0", firmware="V112351",
        protocol_version="01.08")
    by_name = {item["name"]: item for item in decoded}
    assert by_name["bms_realtime_capacity"]["value"] == pytest.approx(98.3)
    assert by_name["bms_realtime_capacity"]["unit"] == "raw"
    assert by_name["bms_realtime_capacity"]["raw_integer"] == 983
    assert by_name["bms_total_current"]["value"] == pytest.approx(0.6)
    assert by_name["bms_cell_average_temperature"]["value"] == \
        pytest.approx(23.0)
    assert by_name["bms_total_current"]["decoder_version"] == \
        BMS_SCALING_DECODER_VERSION

    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        clock = FakeClock()
        transport = FakeReadTransport({
            0x900E: 983, 0x900F: 526, 0x9010: 60, 0x9011: 23,
            0x9012: 99, 0x9013: 100,
        })
        owner, _ = _owner(tmp_path, transport, clock, device_id="inverter_lab")
        try:
            owner.run_cycle()
            history = owner.history(
                start=(clock.base - timedelta(seconds=1)).isoformat(),
                end=(clock.base + timedelta(seconds=2)).isoformat(),
                channels=[
                    "bms_realtime_capacity", "bms_total_current",
                    "bms_cell_average_temperature",
                ],
                limit=100, include_raw=True)
            samples = history["samples"]
            by_name = {item["name"]: item for item in samples}
            capacity = by_name["bms_realtime_capacity"]
            assert capacity["value"] == pytest.approx(98.3)
            assert capacity["unit"] == "raw"
            assert capacity["raw_words"] == [983, 526, 60, 23, 99, 100, 0, 0]
            assert capacity["firmware_scaling_profile"] == "V112351"
            assert by_name["bms_total_current"]["value"] == pytest.approx(0.6)
            assert by_name["bms_total_current"]["firmware_scale"] == 0.01
            assert by_name["bms_cell_average_temperature"]["value"] == \
                pytest.approx(23.0)
            assert owner.config.firmware == "V112351"
            assert owner.config.protocol_version == "01.08"
        finally:
            owner.close()


def test_local_history_route_rescales_legacy_rows_and_preserves_raw_evidence():
    device = _device("V112351", "01.08")
    samples = [
        {
            "name": "bms_total_current", "value": 6.0, "unit": "A",
            "decoder_version": "ari-sofar-diagnostics/0.1.0",
            "block_name": "bms_realtime", "raw_words": list(LABOR_RAW),
            "sequence": 1,
        },
        {
            "name": "bms_cell_average_temperature", "value": 2.3,
            "unit": "°C", "decoder_version": "ari-sofar-diagnostics/0.1.0",
            "block_name": "bms_realtime", "raw_words": list(LABOR_RAW),
            "sequence": 1,
        },
        {
            "name": "bms_realtime_capacity", "value": 983, "unit": "raw",
            "decoder_version": "ari-sofar-diagnostics/0.1.0",
            "block_name": "bms_realtime", "raw_words": list(LABOR_RAW),
            "sequence": 1,
        },
        {
            "name": "bms_total_current", "value": 6.0, "unit": "A",
            "decoder_version": "summary/2", "source": "omarchy_summary",
            "sequence": 2,
        },
        {
            "name": "bms_cell_average_temperature", "value": 2.3,
            "unit": "°C", "decoder_version": "summary/2",
            "source": "omarchy_summary", "bms_scaling_profile": "V112351",
            "sequence": 3,
        },
        {
            "name": "bms_total_current", "value": 0.6, "unit": "A",
            "decoder_version": BMS_SCALING_DECODER_VERSION,
            "sequence": 4,
        },
    ]
    result = _apply_bms_firmware_scaling(device, samples)
    by_key = {(item["sequence"], item["name"]): item for item in result}
    current = by_key[(1, "bms_total_current")]
    assert current["value"] == pytest.approx(0.6)
    assert current["raw_words"] == LABOR_RAW
    assert current["raw_integer"] == 60
    assert current["firmware_scaling_profile"] == "V112351"
    assert current["firmware_scaling_transformation"] == \
        "redecoded_from_preserved_raw_words"
    temperature = by_key[(1, "bms_cell_average_temperature")]
    assert temperature["value"] == pytest.approx(23.0)
    capacity = by_key[(1, "bms_realtime_capacity")]
    assert capacity["value"] == pytest.approx(98.3)
    assert capacity["unit"] == "raw"
    assert capacity["unit_status"] == "unresolved"
    assert capacity["raw_integer"] == 983
    legacy_summary = by_key[(2, "bms_total_current")]
    assert legacy_summary["value"] == pytest.approx(0.6)
    assert legacy_summary["value_before_firmware_scaling"] == 6.0
    assert legacy_summary["firmware_scaling_transformation"] == \
        "rescaled_from_legacy_summary_documented_scale"
    already_scaled = by_key[(3, "bms_cell_average_temperature")]
    assert already_scaled["value"] == pytest.approx(2.3)
    marked = by_key[(4, "bms_total_current")]
    assert marked["value"] == pytest.approx(0.6)
    # ARI V120005 documented scales are already the verified builder scales.
    ari_sample = [{
        "name": "bms_cell_average_temperature", "value": 8.0, "unit": "°C",
        "decoder_version": "summary/2", "source": "omarchy_summary",
    }]
    _apply_bms_firmware_scaling(_device("V120005", "01.36"), ari_sample)
    assert ari_sample[0]["value"] == pytest.approx(8.0)


def test_energy_balance_uses_persistent_selected_pcu_identity_for_labor():
    now = datetime(2026, 12, 27, 9, 50, tzinfo=timezone.utc)
    stamp = (now - timedelta(seconds=5)).isoformat()

    def measurement(name, value, unit):
        return {
            "name": name, "value": value, "unit": unit,
            "response_received_at": stamp, "recorded_at": stamp,
            "request_started_at": stamp,
            "communication_outcome": "success", "decode_outcome": "success",
            "fresh": True, "semantic_status": "documented_unverified",
        }

    latest = {"measurements": [
        measurement("pcu_selector", 1, "code"),
        measurement("pcu_selected_lv_voltage_v", 52.6, "V"),
        measurement("pcu_selected_lv_current_a", 0.5, "A"),
        measurement("pcu_selected_lv_power_w", 30.0, "W"),
    ]}
    selector_check = {
        "consistent": True, "before_raw": [1], "after_raw": [1],
        "attribution": "verified", "identity_verified": True,
        "identity_checked": True, "identity_module_id": 1,
        "identity_serial_ascii": "SYNTH-LABOR-PCU-1",
        "identity_source": "pcu_selected_identity_last_verified",
        "withheld_reason": None,
        "identity": {
            "verified": True, "module_id": 1,
            "serial_ascii": "SYNTH-LABOR-PCU-1",
        },
    }
    snapshot = {"blocks": {
        "pcu_selector": {
            "name": "pcu_selector", "address": 0x6044, "count": 1,
            "outcome": "success", "fresh": True, "raw_words": [1],
            "selector_check": selector_check,
            "response_received_at": stamp,
        },
    }}
    modules = extract_pcu_modules(snapshot, latest, now)
    module = modules[1]
    assert module["identity_verified"] is True
    assert module["serial_ascii"] == "SYNTH-LABOR-PCU-1"
    assert module["attribution_withheld"] is False
    assert module["attribution_reason"] is None
    assert module["fresh"] is True
    assert module["low_side_power_w"]["value"] == pytest.approx(30.0)
    assert module["calculated_lv_vi_w"]["value"] == pytest.approx(26.3)
