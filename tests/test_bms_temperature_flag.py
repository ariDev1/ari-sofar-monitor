"""Focused synthetic tests for the firmware-specific BMS low-temperature flag.

No test opens a serial port, gateway, real inverter or production database.
All evidence is synthetic and uses isolated temporary databases.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import asyncio
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.control.bms import evaluate_bms
from ari_sofar.control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    bms_firmware_profile,
    interpret_bms_low_temperature_indication,
)
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.system_log import _bms_environment_context, _derive_bms_events
from ari_sofar.diagnostics import DiagnosticsJob, decode_diagnostic_block, \
    load_diagnostic_catalogue
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems_controller.execution import bms_safety_blockers
from ari_sofar.ems_controller.plan import BLOCK_SPECS, decode_block
from ari_sofar.devices import load_settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries

from test_control_phase41 import _populate_control_evidence
from test_ems_controller import (
    DEFAULT_WORDS, ReadOnlyFakeTransport, _controller,
)
from test_interactive_control import _add_aux, _service

ROOT = Path(__file__).parents[1]


def _device():
    return replace(
        load_settings(ROOT / "config.example.toml").devices[0],
        id="inverter_home", name="Synthetic ARI", model="HYD 10KTL-3PH",
        firmware="V120005", protocol_version="01.36", address="SET_LOCALLY")


def test_bms_firmware_mapping_flag_interpretation_and_safety_metadata():
    v33 = bms_firmware_profile(10033)
    v12 = bms_firmware_profile(10012)
    assert v33["firmware"] == "V010033"
    assert v33["thresholds"]["activation_threshold_c"] == 5.0
    assert v33["thresholds"]["release_threshold_c"] == 10.9
    assert v33["thresholds"]["runtime_configuration_verified"] is False
    assert v12["firmware"] == "V010012"
    assert v12["thresholds"]["release_threshold_c"] == 5.9
    unknown = bms_firmware_profile(99999)
    assert unknown["firmware"] is None
    assert unknown["thresholds"] is None
    assert unknown["mapping_status"] == "unresolved_no_reviewed_bms_profile"

    flagged = interpret_bms_low_temperature_indication(
        [0x1000, 0], bms_version_raw=[10033], battery_temperature_c=5.0)
    assert flagged["flag_set"] is True
    assert flagged["status"] == "asserted"
    assert flagged["raw_words"] == [0x1000, 0]
    assert flagged["raw_u32"] == 0x10000000
    assert flagged["mask"] == 0x1000
    assert flagged["bit"] == 12 and flagged["physical_bit"] == 12
    assert flagged["u32_bit"] == 28
    assert flagged["operator_message"] == \
        "Battery low-temperature charging indication"
    assert flagged["active_operator_message"] == \
        "Battery low-temperature charging indication"
    assert flagged["threshold_basis"] == \
        "firmware_derived_default_not_runtime_configuration"
    assert flagged["runtime_configuration_verified"] is False
    assert flagged["temperature_assessment"]["region"] == \
        "default_activation_region"
    assert flagged["temperature_assessment"]["firmware_default_only"] is True
    assert flagged["safety"]["harmless"] is False
    assert flagged["safety"]["confirmed_fault"] is False
    assert flagged["safety"]["unconditional_charge_prohibition_proven"] is False
    assert flagged["safety"]["autonomous_execution_blocker_preserved"] is True
    assert flagged["safety"]["control_permission_granted"] is False
    assert flagged["raw_evidence_preserved"] is True

    clear = interpret_bms_low_temperature_indication(
        0, bms_version_raw=10012, battery_temperature_c=23.0)
    assert clear["flag_set"] is False
    assert clear["status"] == "clear"
    assert clear["active_operator_message"] is None
    assert clear["firmware"]["firmware"] == "V010012"
    assert clear["temperature_assessment"]["region"] == "default_release_region"
    # A combined U32 bit 28 is equivalent to word-0 bit 12 in [word0, word1].
    combined = interpret_bms_low_temperature_indication(
        alarm_u32=0x10000000, bms_version_raw=10033)
    assert combined["flag_set"] is True


def test_decoders_preserve_raw_words_and_emit_exact_operator_message():
    decoded = decode_block(BLOCK_SPECS["bms_alarms"], [0x1000, 0])
    assert decoded["alarms_raw"] == 0x10000000
    assert decoded["nonzero"] is True
    assert decoded["bit_meanings_verified"] is False
    assert decoded["low_temperature_charging"]["flag_set"] is True
    assert decoded["low_temperature_charging_message"] == \
        "Battery low-temperature charging indication"
    assert decoded["low_temperature_charging"]["raw_words"] == [0x1000, 0]
    assert decoded["low_temperature_charging"]["firmware"]["firmware"] is None

    catalogue = load_diagnostic_catalogue(
        ROOT / "registers/sofar_g3_aux_122_candidate8.toml")
    job = DiagnosticsJob(catalogue)
    definitions = {definition.id: definition
                   for definition in catalogue.definitions}
    block = next(block for block in job.plan_by_name["bms"].blocks
                 if block.name == "bms_alarms")
    payload = decode_diagnostic_block(block, definitions, [0x1000, 0])
    field = payload["fields"]["bms_alarms"]
    assert field["raw_words"] == [0x1000, 0]
    assert field["value"] == 0x10000000
    assert field["low_temperature_charging"]["flag_set"] is True
    assert field["low_temperature_charging_message"] == \
        "Battery low-temperature charging indication"
    assert payload["field_interpretations"]["bms_low_temperature_charging"][
        "safety"]["harmless"] is False

    # Catalogue documentation carries the firmware-specific meaning/defaults.
    by_id = {definition.id: definition
             for definition in catalogue.definitions}
    for name in ("bms_version", "bms_alarms"):
        definition = by_id[name]
        if name == "bms_alarms":
            assert "Battery low-temperature charging indication" in \
                definition.applicability
            assert "5.0" in definition.applicability and "10.9" in \
                definition.applicability and "5.9" in definition.applicability
            assert "not runtime configuration" in definition.applicability
        else:
            assert "10033->V010033" in definition.applicability
            assert "10012->V010012" in definition.applicability


def test_queries_and_adapter_expose_firmware_flag_dynamic_limits_and_power(
        tmp_path):
    production = tmp_path / "production.sqlite"
    now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    device = _device()
    _populate_control_evidence(production, device, now)
    store = Store(production)
    try:
        _add_aux(store, device.id, now, "device_metadata", [
            ("bms_version", 0x900B, 1, (10033,), 10033, "success"),
        ])
    finally:
        store.close()

    queries = EvidenceQueries(production)
    status = queries.bms_status_evidence(device.id)
    assert status["firmware"]["firmware"] == "V010033"
    assert status["raw_version_code"] == 10033
    assert status["low_temperature_charging"]["flag_set"] is True
    assert status["low_temperature_charging"]["operator_message"] == \
        "Battery low-temperature charging indication"
    assert status["low_temperature_charging"]["thresholds"][
        "activation_threshold_c"] == 5.0
    assert status["low_temperature_charging"]["thresholds"][
        "release_threshold_c"] == 10.9
    assert status["low_temperature_charging"]["thresholds"][
        "runtime_configuration_verified"] is False
    limits = status["dynamic_current_limits"]
    assert limits["charge_limit_a"] == 2.66
    assert limits["discharge_limit_a"] == 13.33
    assert limits["charge_raw_words"] == [266]
    assert limits["dynamic_bms_authority"] == "unverified_not_a_permission"
    power = status["equivalent_power"]
    assert power["battery_voltage_v"] == 406.5
    assert power["charge"]["raw_product_w"] == \
        pytest.approx(406.5 * 2.66, rel=1e-6)
    assert power["charge"]["conservative_power_limit_w"] == \
        pytest.approx(406.5 * 2.66 * 0.9, rel=1e-6)
    assert power["discharge"]["raw_product_w"] == \
        pytest.approx(406.5 * 13.33, rel=1e-6)
    assert status["configured_limits_context"][
        "configured_charge_limit_a"]["value_a"] == 35.0
    assert status["safety"]["harmless"] is False

    adapter = ProductionMeasurementAdapter(queries)
    frame = adapter.frame_for_device(
        device, now=(now + timedelta(seconds=2)).isoformat(),
        validation_options={"freshness_policy": DEFAULT_FRESHNESS_POLICY})
    alarm = frame.measurements["bms_alarm_raw"].value
    assert alarm["alarm_words"]["bms_alarms"] == [0x1000, 0]
    assert alarm["low_temperature_charging"]["flag_set"] is True
    assert alarm["low_temperature_charging"]["operator_message"] == \
        "Battery low-temperature charging indication"
    assert alarm["low_temperature_charging"]["firmware"]["firmware"] == \
        "V010033"
    assert alarm["active_operator_message"] == \
        "Battery low-temperature charging indication"
    assert alarm["bit_meanings_status"] == "unresolved"
    bit28 = next(bit for bit in alarm["alarm_bits"]
                 if bit["u32_bit"] == 28)
    assert bit28["meaning_status"] == "unresolved"
    assert bit28["operator_message"] == \
        "Battery low-temperature charging indication"
    bms = evaluate_bms(frame, DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time))
    assert bms["low_temperature_charging"]["flag_set"] is True
    assert bms["charge_permission"]["status"] == "unknown"
    assert bms["charge_limit"]["usable_for_control"] is False


def test_controller_exposes_interpretation_power_and_keeps_bms_blocker(tmp_path):
    words = dict(DEFAULT_WORDS)
    words.update({0x9016: 0x1000, 0x9017: 0, 0x0604: 4000, 0x0607: 5})
    transport = ReadOnlyFakeTransport(words)
    controller, _clock = _controller(tmp_path, transport)
    try:
        report = controller.run_cycle()
        protection = report["evidence"]["protection"]
        assert protection["bms_alarms_raw"] == 0x10000000
        assert protection["bms_low_temperature_charging"]["flag_set"] is True
        assert protection["bms_low_temperature_charging"]["operator_message"] == \
            "Battery low-temperature charging indication"
        assert protection["bms_low_temperature_charging_message"] == \
            "Battery low-temperature charging indication"
        assert protection["battery_charge_current_limit_a"] == 2.66
        assert protection["battery_discharge_current_limit_a"] == 13.33
        assert protection["battery_charge_equivalent_power"][
            "raw_product_w"] > 0
        assert protection["battery_discharge_equivalent_power"][
            "raw_product_w"] > 0
        assert protection["battery_equivalent_power_formula"].endswith(
            "not a BMS permission")
        assert "bms_alarm_bits_unresolved" not in \
            bms_safety_blockers(protection)
        assert "bms_alarm_bit28_unresolved" not in \
            bms_safety_blockers(protection)
        assert "bms_protection_active" in bms_safety_blockers({
            **protection, "bms_protection_0_raw": 1})
        assert "bms_alarm_bits_unresolved" in bms_safety_blockers({
            **protection, "bms_alarms_raw": 0x30000000})
        assert report["physical_write_capability"] is False
    finally:
        controller.close()


def test_system_log_records_flag_transition_with_temperature_and_limits(
        tmp_path):
    app, home, _lab, production = _service(tmp_path)
    now = datetime.now(timezone.utc) + timedelta(seconds=5)
    store = Store(production)
    try:
        _add_aux(store, home.id, now - timedelta(seconds=4),
                 "device_metadata", [
                     ("bms_version", 0x900B, 1, (10033,), 10033, "success")])
        _add_aux(store, home.id, now - timedelta(seconds=3),
                 "diagnostics_bms", [
                     ("bms_realtime", 0x900E, 8,
                      (100, 4000, 10, 50, 55, 100, 0, 0), {
                          "fields": {
                              "bms_protection_0": {
                                  "raw_words": [0], "value": 0},
                              "bms_protection_1": {
                                  "raw_words": [0], "value": 0},
                              "bms_cell_average_temperature": {
                                  "parameter_id": "bms_cell_average_temperature",
                                  "address": 0x9011, "raw_words": [50],
                                  "value": 5.0, "unit": "°C",
                                  "scale": 0.1, "data_type": "U16"},
                          }}, "success"),
                     ("bms_alarms", 0x9016, 2, (0, 0), {
                         "fields": {"bms_alarms": {
                             "parameter_id": "bms_alarms",
                             "address": 0x9016, "raw_words": [0, 0],
                             "value": 0, "unit": "bitmask"}}}, "success")])
        _add_aux(store, home.id, now - timedelta(seconds=2),
                 "diagnostics_battery_limits", [
                     ("battery_current_limits", 0x0644, 2, (266, 1333), {
                         "fields": {
                             "battery_charge_current_limit": {
                                 "parameter_id": "battery_charge_current_limit",
                                 "address": 0x0644, "raw_words": [266],
                                 "value": 2.66, "unit": "A"},
                             "battery_discharge_current_limit": {
                                 "parameter_id": "battery_discharge_current_limit",
                                 "address": 0x0645, "raw_words": [1333],
                                 "value": 13.33, "unit": "A"}}},
                      "success")])
        _add_aux(store, home.id, now - timedelta(seconds=1),
                 "diagnostics_bms", [
                     ("bms_realtime", 0x900E, 8,
                      (100, 4000, 10, 50, 55, 100, 0, 0), {
                          "fields": {
                              "bms_protection_0": {
                                  "raw_words": [0], "value": 0},
                              "bms_protection_1": {
                                  "raw_words": [0], "value": 0},
                              "bms_cell_average_temperature": {
                                  "parameter_id": "bms_cell_average_temperature",
                                  "address": 0x9011, "raw_words": [50],
                                  "value": 5.0, "unit": "°C",
                                  "scale": 0.1, "data_type": "U16"},
                          }}, "success"),
                     ("bms_alarms", 0x9016, 2, (0x1000, 0), {
                         "fields": {"bms_alarms": {
                             "parameter_id": "bms_alarms",
                             "address": 0x9016, "raw_words": [0x1000, 0],
                             "value": 0x10000000, "unit": "bitmask"}}},
                      "success")])
        _add_aux(store, home.id, now,
                 "diagnostics_bms", [
                     ("bms_realtime", 0x900E, 8,
                      (100, 4000, 10, 110, 55, 100, 0, 0), {
                          "fields": {
                              "bms_protection_0": {
                                  "raw_words": [0], "value": 0},
                              "bms_protection_1": {
                                  "raw_words": [0], "value": 0},
                              "bms_cell_average_temperature": {
                                  "parameter_id": "bms_cell_average_temperature",
                                  "address": 0x9011, "raw_words": [110],
                                  "value": 11.0, "unit": "°C",
                                  "scale": 0.1, "data_type": "U16"},
                          }}, "success"),
                     ("bms_alarms", 0x9016, 2, (0, 0), {
                         "fields": {"bms_alarms": {
                             "parameter_id": "bms_alarms",
                             "address": 0x9016, "raw_words": [0, 0],
                             "value": 0, "unit": "bitmask"}}}, "success")])
    finally:
        store.close()

    events, _truncated = _derive_bms_events(
        production, [{"id": home.id, "name": home.name}],
        (now - timedelta(seconds=60)).isoformat(),
        (now + timedelta(seconds=1)).isoformat(), with_status=True)
    alarm_events = [event for event in events
                    if event["event_type"] in
                    ("bms_warning_changed", "bms_warning_cleared")]
    assert len(alarm_events) == 2
    asserted, cleared = alarm_events
    assert asserted["severity"] == "WARNING"
    assert "Battery low-temperature charging indication" in asserted["message"]
    context = asserted["metadata"]
    assert context["bms_low_temperature_charging"]["flag_set"] is True
    assert context["bms_low_temperature_charging"]["operator_message"] == \
        "Battery low-temperature charging indication"
    assert context["bms_low_temperature_charging"]["raw_words"] == [0x1000, 0]
    assert context["bms_firmware"]["firmware"] == "V010033"
    assert context["bms_low_temperature_charging"]["thresholds"][
        "release_threshold_c"] == 10.9
    assert context["bms_low_temperature_charging"]["thresholds"][
        "runtime_configuration_verified"] is False
    assert context["bms_cell_average_temperature"]["value"] == 5.0
    assert context["battery_temperature_c"] is not None
    assert context["dynamic_current_limits"]["charge_limit_a"] == 2.66
    assert context["dynamic_current_limits"]["discharge_limit_a"] == 13.33
    assert context["equivalent_power"]["charge"]["raw_product_w"] > 0
    assert context["transition_kind"] == \
        "low_temperature_charging_indication_asserted"
    assert cleared["severity"] == "SUCCESS"
    assert cleared["metadata"]["transition_kind"] == \
        "low_temperature_charging_indication_cleared"
    assert cleared["metadata"]["bms_low_temperature_charging"][
        "flag_set"] is False
    assert cleared["metadata"]["bms_low_temperature_charging"]["safety"][
        "harmless"] is False


def test_devices_api_exposes_bms_status_and_frontend_wording_contract(tmp_path):
    production = tmp_path / "production.sqlite"
    now = datetime.now(timezone.utc)
    device = _device()
    # Reuse the complete control-evidence fixture and add metadata version.
    _populate_control_evidence(production, device, now)
    store = Store(production)
    try:
        _add_aux(store, device.id, now, "device_metadata", [
            ("bms_version", 0x900B, 1, (10033,), 10033, "success")])
    finally:
        store.close()
    settings = load_settings(ROOT / "config.example.toml")
    settings = replace(settings, database=str(production), devices=(device,))
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    app = create_app(settings, {device.id: catalogue}, str(production),
                     start_workers=False)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get("/api/v1/devices")).json()
            item = payload["devices"][0]
            status = item["bms_status"]
            assert status["low_temperature_charging"]["flag_set"] is True
            assert status["operator_message"] == \
                "Battery low-temperature charging indication"
            assert status["equivalent_power"]["charge"]["raw_product_w"] > 0
        finally:
            await client.close()

    asyncio.run(run())
    measurements = (ROOT / "src/ari_sofar/web/frontend/js/measurements.js"
                    ).read_text()
    ems_js = (ROOT / "src/ari_sofar/web/frontend/js/ems-controller.js"
              ).read_text()
    drawers = (ROOT / "src/ari_sofar/web/frontend/js/drawers.js").read_text()
    for source in (measurements, ems_js, drawers):
        assert "Battery low-temperature charging indication" in source
    assert "V010033" in measurements and "10.9" in measurements
    assert "V010012" in measurements and "5.9" in measurements
    assert "equivalent" in measurements.lower()
    assert "derived battery" not in measurements.lower()
