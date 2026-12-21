"""Firmware-aware register/measurement semantics and control audit inventory."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from ari_sofar.control.capabilities import resolve_control_capabilities
from ari_sofar.control.firmware_semantics import (
    attach_firmware_semantics, control_applicability_notes,
    feed_in_mode_interpretation, firmware_semantics_summary,
    interpret_register, measurement_validity_notes)
from ari_sofar.control.inventory import control_function_inventory
from ari_sofar.ems.analysis import build_frame

ROOT = Path(__file__).parents[1]


def _device(firmware, protocol):
    return SimpleNamespace(
        id="inverter_home", name="ARI", model="HYD 10KTL-3PH",
        firmware=firmware, protocol_version=protocol, transport="remote_rtu",
        gateway_channel="inverter_1", control_enabled=True,
        control_commissioned_commands=None, control_disabled_reason="")


def test_v120005_and_v112351_pcc_register_interpretation_distinguishes_placeholder():
    v120 = interpret_register("V120005", "01.36", 0x1060, [1])
    v112 = interpret_register("V112351", "01.08", 0x1060, [0])
    assert v120["status"] == "implemented_persisted_boolean_pcc_meter_control"
    assert v120["physical_validity"] == "valid_boolean_field"
    assert v120["write_authority_granted"] is False
    assert v112["status"] == "unpopulated_response_placeholder"
    assert v112["physical_validity"] == "unpopulated_placeholder"
    assert "must not be decoded" in v112["interpretation"]
    assert "placeholder" in v112["raw_value_note"]
    # Internal diagnostics and unresolved calibration/purchase fields.
    assert interpret_register("V120005", "01.36", 0x06CF, [0])["status"] == "unpopulated_zero_field"
    assert interpret_register("V112351", "01.08", 0x06D0, [0])["status"] == "unpopulated_zero_field"
    assert interpret_register("V120005", "01.36", 0x06C5, [0])["status"] == (
        "copied_telemetry_word_physical_validity_unresolved")
    assert interpret_register("V120005", "01.36", 0x1069, [0])["status"] == (
        "calibration_readback_populated_mask_unsupported")
    assert interpret_register("V112351", "01.08", 0x106B, [0])["status"] == (
        "readback_populated_mask_unsupported_conflict")
    assert interpret_register("V120005", "01.36", 0x118D, [0, 0])["status"] == (
        "revision_conflicting_sign_scope")
    unknown = interpret_register("UNKNOWN", "9.9", 0x1060, [0])
    assert unknown["status"] == "unresolved_no_firmware_profile"


def test_feed_in_mode_readback_semantics_keep_conflicting_modes_blocked():
    assert feed_in_mode_interpretation(0)["write_allowed"] is True
    assert feed_in_mode_interpretation(1)["write_allowed"] is True
    for mode in (2, 3):
        result = feed_in_mode_interpretation(mode)
        assert result["write_allowed"] is False
        assert result["status"].startswith("revision_conflict")
    assert feed_in_mode_interpretation(99)["write_allowed"] is False


def test_v112_measurement_validity_notes_and_attachment_never_change_values():
    v112 = measurement_validity_notes("V112351", "01.08")
    assert "absf32" in v112["notes"]["inverter_active_power_total_w"]
    assert "not to" not in v112["notes"]["inverter_active_power_total_w"]
    assert "P2" in v112["notes"]["pcc_active_power_total_w"]
    assert "unpopulated" in v112["notes"]["bus_voltage_llc"]
    assert "scaling" in v112["notes"]["bms_cell_average_temperature"]
    assert v112["unproven_scope"]
    device = _device("V112351", "01.08")
    frame = build_frame(
        device_id="inverter_home", device_name="ARI", source="test",
        channels={
            "inverter_active_power_total": {
                "value": -37.0, "unit": "W", "quality": "valid",
                "observed_at": "2026-01-01T00:00:00+00:00"},
            "pcc_active_power_total": {
                "value": 12.0, "unit": "W", "quality": "valid",
                "observed_at": "2026-01-01T00:00:00+00:00"},
        },
        reference_time="2026-01-01T00:00:01+00:00",
        generated_at="2026-01-01T00:00:01+00:00",
        metadata={"device_firmware": "V112351"})
    before = frame.usable_value("inverter_active_power_total_w")
    attached = attach_firmware_semantics(frame, device)
    assert attached.usable_value("inverter_active_power_total_w") == before
    semantics = attached.metadata["firmware_semantics"]
    assert semantics["profile_id"] == "hyd_g3_v112351_0108"
    assert semantics["value_changed"] is False
    assert "inverter_active_power_total_w" in semantics["measurement_notes"]
    provenance = attached.measurements["inverter_active_power_total_w"].provenance[
        "firmware_semantics"]
    assert provenance["value_changed"] is False
    assert "absf32" in provenance["note"]
    assert control_applicability_notes(
        "V120005", "01.36", "feed_in_limit")["note"]


def test_capability_and_inventory_expose_firmware_notes_and_blocked_unresolved():
    device = _device("V120005", "01.36")
    evidence = {
        "capability_evidence": {
            "remote1_mask": [15, 65535, 65535, 4095],
            "remote3_mask": [0, 1023, 65535, 65535],
            "config_basic_mask": [65535, 65535, 65535, 65535],
            "config_battery_mask": [0, 4, 2047, 65535],
        },
        "configuration_readback": {},
    }
    caps = resolve_control_capabilities(
        device, evidence, extended_available=False,
        current_operating_mode=0)
    assert caps["firmware_semantics"]["profile_id"] == "hyd_g3_v120005_0136"
    assert "0x1060" in caps["firmware_semantics"]["register_interpretations"]
    by_id = {item["id"]: item for item in caps["commands"]}
    assert by_id["feed_in_limit"]["firmware_notes"]
    assert by_id["unbalanced_support"]["firmware_notes"]
    inventory = control_function_inventory(device=device, capabilities=caps,
                                           firmware_semantics=caps["firmware_semantics"])
    assert inventory["write_authority_granted"] is False
    entries = {item["id"]: item for item in inventory["entries"]}
    for required in ("operating_mode_self_use_passive", "passive_schedule_gdes_blo_bup",
                     "feed_in_limitation", "remote_on_off", "unbalanced_support",
                     "pcc_power_bias", "pcc_purchase_control", "peak_shaving",
                     "time_of_use", "timed_charge_discharge", "svg_reactive",
                     "per_phase_active_reactive_setpoint"):
        assert required in entries
    assert entries["unbalanced_support"]["physical_execution"] == "blocked"
    assert entries["pcc_power_bias"]["physical_execution"] == "blocked"
    assert entries["pcc_purchase_control"]["physical_execution"] == "blocked"
    assert any("0x04" in item for item in entries["unbalanced_support"]["blockers"])
    assert entries["feed_in_limitation"]["firmware_notes"]
    resolutions = inventory["question_resolutions"]
    assert set(resolutions) == {
        "pcc_power_bias", "pcc_purchase_control", "feed_in_regulation",
        "extended_passive_scheduling", "unbalanced_support"}
    assert resolutions["extended_passive_scheduling"]["physical_execution_blocked"] is True
    assert resolutions["unbalanced_support"]["physical_execution_blocked"] is True
    summary = firmware_semantics_summary(device)
    assert summary["write_authority_granted"] is False
