"""Interactive physical-control panel backend tests (synthetic/offline only)."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME

from test_ems_runtime import (CATALOGUE, build_production_db, make_config,
                              synthetic_device)

ROOT = Path(__file__).parents[1]


def _add_aux(store, device_id, at, kind, blocks):
    snapshot = f"snap-{kind}-{at.timestamp()}"
    store.begin_auxiliary(snapshot, device_id, kind, at.isoformat(),
                          "sofar_g3_aux_122_research", "0.8.0-candidate9",
                          "ari-sofar-diagnostics/0.1.0", status="completed")
    for parameter_id, address, count, raw, value, outcome in blocks:
        result = BlockResult(parameter_id, address, count, at,
                             at if outcome == "success" else None, 5.0,
                             raw, outcome)
        block_id = store.add_auxiliary_block(snapshot, parameter_id, result)
        if value is not None and outcome == "success":
            store.add_auxiliary_value(block_id, value, "mixed", "test",
                                      "documented_unverified", "synthetic",
                                      "ari-sofar-diagnostics/0.1.0")
    store.finish_auxiliary(snapshot, at.isoformat(), status="completed")


def _seed_control_evidence(database, device, at):
    store = Store(database)
    try:
        _add_aux(store, device.id, at, "diagnostics_passive_configuration", [
            ("remote_control_mask", 0x1100, 4,
             (15, 65535, 65535, 4095), "0x000FFFFFFFFF0FFF", "success"),
            ("remote3_mask", 0x1180, 4,
             (0, 1023, 65535, 65535), "0x000003FFFFFFFFFF", "success"),
            ("energy_storage_mode", 0x1110, 1, (0,), {
                "fields": {"energy_storage_mode": {
                    "parameter_id": "energy_storage_mode", "address": 0x1110,
                    "raw_words": [0], "value": 0, "unit": "mode",
                    "scale": 1, "data_type": "U16"}}}, "success"),
            ("power_control_flags", 0x1105, 1, (0,), 0, "success"),
            ("remote_on_off_control", 0x1104, 1, (1,), 1, "success"),
            ("passive_timeout_group", 0x1184, 2, (0, 0), {
                "fields": {
                    "passive_timeout": {
                        "parameter_id": "passive_timeout", "address": 0x1184,
                        "raw_words": [0], "value": 0, "unit": "s",
                        "scale": 1, "data_type": "U16",
                        "semantic_status": "documented_unverified"},
                    "passive_timeout_action": {
                        "parameter_id": "passive_timeout_action",
                        "address": 0x1185, "raw_words": [0], "value": 0,
                        "unit": "mode", "scale": 1, "data_type": "U16",
                        "semantic_status": "documented_unverified"}}}, "success"),
            ("passive_setpoints", 0x1187, 6, (0, 0, 0, 100, 0, 100), {
                "fields": {
                    "passive_manual_gdes": {
                        "parameter_id": "passive_manual_gdes",
                        "address": 0x1187, "raw_words": [0, 0],
                        "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_min": {
                        "parameter_id": "passive_battery_min",
                        "address": 0x1189, "raw_words": [0, 100],
                        "value": 100, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_max": {
                        "parameter_id": "passive_battery_max",
                        "address": 0x118B, "raw_words": [0, 100],
                        "value": 100, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"}}}, "success"),
            ("passive_scheduling_block", 0x1187, 10, (0,) * 10, {
                "fields": {
                    "passive_manual_gdes": {
                        "parameter_id": "passive_manual_gdes",
                        "address": 0x1187, "raw_words": [0, 0],
                        "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_min": {
                        "parameter_id": "passive_battery_min",
                        "address": 0x1189, "raw_words": [0, 100],
                        "value": 100, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_battery_max": {
                        "parameter_id": "passive_battery_max",
                        "address": 0x118B, "raw_words": [0, 100],
                        "value": 100, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_allowed_feed_in": {
                        "parameter_id": "passive_allowed_feed_in",
                        "address": 0x118D, "raw_words": [0, 0],
                        "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"},
                    "passive_allowed_grid_import": {
                        "parameter_id": "passive_allowed_grid_import",
                        "address": 0x118F, "raw_words": [0, 0],
                        "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I32", "semantic_status": "documented_unverified",
                        "sign_status": "unresolved"}}}, "success"),
        ])
        _add_aux(store, device.id, at, "diagnostics_regulation_research", [
            ("config_basic_mask", 0x1000, 4,
             (16895, 25598, 30, 65535), "0x41FF63FE001EFFFF", "success"),
            ("config_battery_mask", 0x1040, 4,
             (0, 4, 2047, 65535), "0x0000000407FFFFFF", "success"),
            ("export_limitation_mode", 0x1023, 1, (0,), {
                "fields": {"export_limitation_mode": {
                    "parameter_id": "export_limitation_mode", "address": 0x1023,
                    "raw_words": [0], "value": 0, "unit": "mode", "scale": 1,
                    "data_type": "U16", "semantic_status": "documented_unverified"}}},
             "success"),
            ("export_power_limit", 0x1024, 1, (0,), {
                "fields": {"export_power_limit": {
                    "parameter_id": "export_power_limit", "address": 0x1024,
                    "raw_words": [0], "value": 0, "unit": "W", "scale": 100,
                    "data_type": "U16", "semantic_status": "documented_unverified"}}},
             "success"),
            ("unbalanced_support", 0x1038, 1, (1,), {
                "fields": {"unbalanced_support": {
                    "parameter_id": "unbalanced_support", "address": 0x1038,
                    "raw_words": [1], "value": 1, "unit": "mode", "scale": 1,
                    "data_type": "U16", "semantic_status": "documented_unverified"}}},
             "success"),
            ("parallel_control", 0x1035, 1, (0,), {
                "fields": {"parallel_control": {
                    "parameter_id": "parallel_control", "address": 0x1035,
                    "raw_words": [0], "value": 0, "unit": "mode", "scale": 1,
                    "data_type": "U16", "semantic_status": "documented_unverified"}}},
             "success"),
            ("pcc_power_group", 0x1069, 3, (0, 0, 0), {
                "fields": {
                    "pcc_power_deviation": {
                        "parameter_id": "pcc_power_deviation", "address": 0x1069,
                        "raw_words": [0], "value": 0, "unit": "W", "scale": 1,
                        "data_type": "I16", "semantic_status": "documented_unverified"},
                    "pcc_input_power_control": {
                        "parameter_id": "pcc_input_power_control", "address": 0x106A,
                        "raw_words": [0], "value": 0, "unit": "mode", "scale": 1,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                    "pcc_input_limit_power": {
                        "parameter_id": "pcc_input_limit_power", "address": 0x106B,
                        "raw_words": [0], "value": 0, "unit": "W", "scale": 100,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                }}, "success"),
        ])
    finally:
        store.close()


def _service(tmp_path):
    home = replace(
        synthetic_device("inverter_home", "ARI synthetic"),
        protocol_version="01.36", transport="remote_rtu",
        control_enabled=True,
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block",
            "feed_in_limit", "remote_on_off"),
        gateway_channel="inverter_1")
    lab = replace(synthetic_device("inverter_lab", "Labor synthetic"),
                  firmware="V112351", protocol_version="01.08",
                  transport="remote_rtu", control_enabled=True,
                  control_commissioned_commands=(),
                  gateway_channel="inverter_2")
    production = tmp_path / "production.sqlite"
    now = datetime.now(timezone.utc) - timedelta(seconds=2)
    build_production_db(production, [home, lab], offsets=(0, 1),
                        start=now)
    _seed_control_evidence(production, home, now - timedelta(seconds=1))
    _seed_control_evidence(production, lab,
                           now - timedelta(seconds=1, milliseconds=1))
    config = make_config(tmp_path, [home, lab])
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)
    # Keep these restricted/no-authorization tests hermetic from workstation
    # owner authorization/template files and any live operator session.
    app[RUNTIME].interactive_control.physical_authorization_path = (
        tmp_path / "absent-physical-authorization.json")
    app[RUNTIME].interactive_control.physical_authorization_template_path = (
        tmp_path / "absent-physical-authorization-template.json")
    return app, home, lab, production


def _scenario(tmp_path):
    app, home, lab, production = _service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get(
                f"/api/v1/ems/devices/{home.id}/control")
            assert response.status == 200
            state = await response.json()
            assert state["contract"] == "interactive_physical_control_v1"
            assert state["control_allowed"] is True
            assert state["physical_transmission"] is False
            assert len(state["parameters"]) == 8
            by_key = {item["key"]: item for item in state["parameters"]}
            assert by_key["energy_storage_mode"]["actual_physical_value"] == 0
            assert by_key["gdes_w"]["actual_physical_value"] == 0
            assert by_key["blo_w"]["actual_physical_value"] == 100
            assert by_key["bup_w"]["actual_physical_value"] == 100
            assert by_key["allowed_feed_in_w"]["actual_physical_value"] == 0
            assert by_key["allowed_feed_in_w"]["actual_raw_hex"] == ["0x0000", "0x0000"]
            assert by_key["allowed_feed_in_w"]["read_only"] is True
            assert by_key["allowed_grid_import_w"]["read_only"] is True
            assert by_key["timeout_action"]["read_only"] is True
            assert by_key["gdes_w"]["command_availability"]["physical_executable"] is False
            assert "normalized" in state["live"] and "raw" in state["live"]
            assert state["live"]["metadata"]["raw_and_normalized_separate"] is True
            categories = {item["code"]: item["category"] for item in state["restrictions"]}
            assert categories["firmware_write_width_unverified"] == "missing_firmware_documentation"
            assert "physical_command_gateway_not_deployed" not in categories
            assert "interactive_transport_execution_not_implemented" not in categories
            assert categories["operator_authorization_not_granted"] == "missing_operator_authorization"
            assert categories["bms_charge_discharge_permission_unknown"] == "unverified_battery_permission"
            assert "not an established unconditional charging prohibition" in categories["bms_alarm_bit_meanings_missing"] if False else True
            alarm_detail = next(item["detail"] for item in state["restrictions"]
                                if item["code"] == "bms_alarm_bit_meanings_missing")
            assert "not an established" in alarm_detail
            assert "unconditional charging prohibition" in alarm_detail
            assert "delta" in json.dumps(state["confirmations"]).lower()

            # Labor is independently selectable and its V112351/01.08 command
            # profile and remote-RTU transport are supported. This fixture
            # leaves its operator commissioning list empty, so no commands are
            # available and no ARI physical evidence is inherited.
            lab_state = await (await client.get(
                f"/api/v1/ems/devices/{lab.id}/control")).json()
            assert lab_state["control_allowed"] is True
            assert lab_state["control_forbidden_reason"] is None
            assert lab_state["physical_write_authorized"] is False
            assert lab_state["control_capabilities"]["device_id"] == lab.id
            assert lab_state["control_capabilities"]["transport"]["available"] is True
            assert lab_state["control_capabilities"]["available_commands"] == []
            assert lab_state["control_capabilities"]["firmware_profile"][
                "command_profile_supported"] is True
            assert lab_state["control_capabilities"]["firmware_profile"][
                "physically_verified_commands"] == []
            assert lab_state["control_capabilities"]["firmware_profile"][
                "commissioning_evidence"] == []
            lab_session = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/session", json={})).json()
            assert lab_session["request_status"] == "success"
            assert lab_session["session"]["device_id"] == lab.id
            assert lab_session["session"]["firmware"] == "V112351"
            assert lab_session["session"]["protocol_version"] == "01.08"
            await client.post(f"/api/v1/ems/devices/{lab.id}/control/session/end",
                              json={})

            # No session: propose/review/end fail gracefully.
            no_session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert no_session["request_status"] == "failure"

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "synthetic"})).json()
            assert session["request_status"] == "success"
            assert session["session"]["snapshot_complete"] is True
            assert session["session"]["snapshot_integrity_sha256"]
            assert session["session"]["baseline_metrics"]["pcc_total_w"] is not None
            assert session["state"]["session_active"] is True
            audit_id = session["session"]["audit_session_id"]
            assert audit_id

            # Editing proposals never transmits; read-only fields reject changes.
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 3, "gdes_w": 0,
                                 "blo_w": 100, "bup_w": 150}})).json()
            assert proposed["request_status"] == "success"
            assert proposed["changed_values"]["bup_w"] == 150
            read_only = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"allowed_feed_in_w": 100}})).json()
            assert read_only["request_status"] == "failure"
            assert "read-only" in read_only["error_message"].lower()
            invalid_range = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"gdes_w": 99999}})).json()
            assert invalid_range["request_status"] == "failure"
            invalid_order = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"blo_w": 200, "bup_w": 150}})).json()
            assert invalid_order["request_status"] == "failure"
            assert "Blo" in invalid_order["error_message"]

            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["request_status"] == "success"
            payload = review["review"]
            assert payload["status"] == "prepared_review_only"
            assert payload["physical_transmission"] is False
            assert payload["executable"] is False
            assert payload["command_count"] >= 3
            candidates = {item.get("width_candidate"): item for item in payload["commands"]}
            assert "single_register_fc16" in candidates
            assert "six_word_v122_community" in candidates
            assert "ten_word_v141_v143" in candidates
            six = candidates["six_word_v122_community"]
            ten = candidates["ten_word_v141_v143"]
            assert six["register_address"] == 0x1187 and six["register_width"] == 6
            assert ten["register_address"] == 0x1187 and ten["register_width"] == 10
            assert len(ten["raw_encoded_words"]) == 10
            assert ten["raw_encoded_words"][:6] == six["raw_encoded_words"]
            assert ten["firmware_write_applicability"].startswith("unverified")
            assert six["firmware_write_applicability"].startswith("unverified")
            assert all(item["executable"] is False for item in payload["commands"])
            assert payload["restoration_plan"]["expected_readback"]["bup_w"] == 100
            assert "extended_schedule_candidate" in payload["restoration_plan"]

            apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply["request_status"] == "failure"
            assert apply["error_category"] == "physical_execution_restricted"
            assert apply["executed"] is False
            assert apply["physical_transmission"] is False
            assert apply["blockers"]
            codes = {item["code"] for item in apply["blockers"]}
            assert "firmware_write_width_unverified" in codes
            assert "physical_command_gateway_not_deployed" not in codes
            assert "interactive_transport_execution_not_implemented" not in codes
            assert "operator_authorization_not_granted" in codes
            assert "audit_command_ids" in apply
            assert apply["electrical_before"]["timestamp"]

            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restore["request_status"] == "success"
            assert restore["status"] == "ALREADY_ORIGINAL_NO_WRITE"
            assert restore["restoration_verified"] is True
            assert restore["restoration_write_required"] is False
            assert restore["zero_physical_transmissions"] is True
            assert restore["executed"] is False
            assert restore["restoration_plan"]["expected_readback"]["energy_storage_mode"] == 0
            assert restore["physical_transmission"] is False

            start = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            end = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
            events = await (await client.get(
                f"/api/v1/devices/{home.id}/control-events",
                params={"start": start, "end": end})).json()
            types = [item["event_type"] for item in events["events"]]
            assert "interactive_control_session_requested" in types
            assert "interactive_control_command_reviewed" in types
            assert "interactive_control_apply_requested" in types
            assert "interactive_control_restore_requested" in types
            assert all(item["physical_transmission"] is False for item in events["events"])

            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end", json={})).json()
            assert ended["request_status"] == "success"
            assert ended["state"]["session_active"] is False
            assert ended["session"]["status"] == "ended"
            ended_events = await (await client.get(
                f"/api/v1/devices/{home.id}/control-events",
                params={"start": start, "end": end})).json()
            session_ended = next(item for item in ended_events["events"]
                                 if item["event_type"] ==
                                 "interactive_control_session_ended")
            assert session_ended["summary"].endswith(
                "this event transmitted no command")
            assert "no physical command transmitted" not in session_ended["summary"]

            # Read-only readiness route keeps GET-only semantics and no generic write route.
            assert (await client.post(
                f"/api/v1/ems/devices/{home.id}/control-readiness")).status == 405
            assert (await client.post("/api/v1/control/write")).status == 404
            assert (await client.post(
                f"/api/v1/ems/devices/{home.id}/control-write")).status == 404
            # Audit chain has no physical transmission and is verifiable.
            from ari_sofar.control.audit import ControlAuditStore
            path = tmp_path / "ari-sofar-control-audit.sqlite"
            audit = ControlAuditStore(path)
            try:
                assert audit.verify_chain(audit_id) is True
                rows = audit.commands(audit_id)
                assert rows and all(row["physical_transmission"] is False for row in rows)
                assert all(row["execution_classification"] ==
                           "physical_inverter_preparation" for row in rows)
            finally:
                audit.close()
        finally:
            await client.close()
    asyncio.run(run())


def test_interactive_control_workflow_is_restricted_and_audited(tmp_path):
    _scenario(tmp_path)


def test_ac_power_regulation_readbacks_and_command_specific_readiness(tmp_path):
    app, home, lab, production = _service(tmp_path)
    now = datetime.now(timezone.utc)
    store = Store(production)
    try:
        def research_value(parameter_id, address, raw_words, decoded, unit,
                           scale, data_type):
            return {"fields": {parameter_id: {
                "parameter_id": parameter_id, "address": address,
                "raw_words": raw_words, "decoded_candidate": decoded,
                "unit": unit, "scale": scale, "data_type": data_type,
                "semantic_status": "documented_unverified"}}}
        _add_aux(store, home.id, now, "targeted_regulation_research", [
            ("active_export_limit", 0x1106, 1, (1000,),
             research_value("active_export_limit", 0x1106, [1000], 100.0,
                            "%", 0.1, "U16"), "success"),
            ("active_import_limit", 0x1107, 1, (1000,),
             research_value("active_import_limit", 0x1107, [1000], 100.0,
                            "%", 0.1, "U16"), "success"),
            ("reactive_power_setpoint", 0x1108, 1, (0,),
             research_value("reactive_power_setpoint", 0x1108, [0], 0.0,
                            "%", 0.1, "I16"), "success"),
            ("power_factor_setpoint", 0x1109, 1, (100,),
             research_value("power_factor_setpoint", 0x1109, [100], 1.0,
                            "p.u.", 0.01, "I16"), "success"),
            ("active_power_limit_speed", 0x110A, 1, (100,),
             research_value("active_power_limit_speed", 0x110A, [100], 100,
                            "%", 1, "U16"), "success"),
            ("reactive_power_response_time", 0x110B, 1, (1,),
             research_value("reactive_power_response_time", 0x110B, [1], 0.1,
                            "s", 0.1, "U16"), "success"),
            ("timed_control_enable", 0x1112, 1, (0,),
             research_value("timed_control_enable", 0x1112, [0], 0,
                            "bitmask", 1, "U16"), "success"),
        ])
    finally:
        store.close()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            modes = next(item for item in state["parameters"]
                         if item["key"] == "energy_storage_mode")
            assert [choice["value"] for choice in modes["choices"]] == [0, 3, 4]
            assert "Peak Shaving" in " ".join(choice["label"] for choice in modes["choices"])
            ac = {item["key"]: item for item in state["ac_power_regulation"]}
            assert len(ac) == 19
            for key, expected in (
                    ("power_control_flags", 0),
                    ("active_export_limit", 100.0),
                    ("active_import_limit", 100.0),
                    ("reactive_power_setpoint", 0.0),
                    ("power_factor_setpoint", 1.0),
                    ("active_power_limit_speed", 100),
                    ("reactive_power_response_time", 0.1)):
                assert ac[key]["read_only"] is True
                assert ac[key]["proposal_editable"] is False
                assert ac[key]["command_availability"]["physical_executable"] is False
                assert ac[key]["ari_actual_physical_value"] == expected
            assert ac["power_control_flags"]["capability_mask"]["supported"] is True
            assert "no physical write enabled" in ac[
                "reactive_power_setpoint"]["restriction"].lower()
            for key in ("feed_in_limitation_mode", "feed_in_power_limit_w",
                        "unbalanced_support"):
                assert ac[key]["proposal_editable"] is True
                assert ac[key]["read_only"] is False
                assert ac[key]["command_availability"]["physical_executable"] is False
                assert ac[key]["capability_mask"]["supported"] is True
            assert ac["feed_in_limitation_mode"]["ari_actual_physical_value"] == 0
            assert ac["feed_in_limitation_mode"]["labor_actual_physical_value"] == 0
            assert ac["feed_in_limitation_mode"]["actual_observed_at"]
            assert ac["feed_in_power_limit_w"]["ari_actual_physical_value"] == 0
            assert ac["unbalanced_support"]["ari_actual_physical_value"] == 1
            assert ac["unbalanced_support"]["labor_actual_physical_value"] == 1
            assert ac["pcc_purchase_control_enable"]["read_only"] is True
            assert ac["pcc_purchase_control_enable"]["ari_actual_physical_value"] == 0
            assert ac["pcc_purchase_power_limit_w"]["read_only"] is True
            assert ac["pcc_power_bias_w"]["read_only"] is True
            assert ac["pcc_power_bias_w"]["ari_actual_physical_value"] == 0
            assert "falsify PCC measurements" in ac["pcc_power_bias_w"]["restriction"]
            assert "bypass export restrictions" in ac["pcc_power_bias_w"]["restriction"]
            assert ac["pcc_purchase_control_enable"]["capability_mask"]["supported"] is False
            assert ac["peak_shaving_max_import_power_w"]["capability_mask"]["supported"] is True
            assert ac["peak_shaving_max_import_power_w"]["actual_physical_value"] is None
            assert ac["peak_shaving_max_import_power_w"]["read_only"] is True
            assert ac["peak_shaving_grid_charge_enable"]["capability_mask"]["supported"] is False
            assert ac["peak_shaving_backup_soc_limit_pct"]["capability_mask"]["supported"] is False
            assert ac["timed_control_enable"]["read_only"] is True
            assert ac["timed_control_enable"]["proposal_editable"] is False
            assert ac["timed_control_enable"]["ari_actual_physical_value"] == 0
            assert ac["timed_control_enable"]["actual_raw_words"] == [0]
            assert ac["timed_control_enable"]["capability_mask"]["supported"] is True
            assert "0x1113-0x112F" in ac["timed_control_enable"]["restriction"]
            assert ac["self_use_deadband_w"]["read_only"] is True
            assert ac["self_use_deadband_w"]["actual_physical_value"] is None
            assert "100 W" in ac["self_use_deadband_w"]["documented_meaning"]
            # No physical control is exposed for unsupported/unverified parameters.
            assert all(not item["command_availability"]["physical_executable"]
                       for item in ac.values())

            readiness = {item["category"]: item for item in state["command_readiness"]}
            assert set(readiness) == {
                "operating_mode_selection", "passive_scheduling",
                "ac_power_regulation", "configuration_restoration"}
            assert "firmware_write_width_unverified" not in \
                readiness["operating_mode_selection"]["applicable_blocker_codes"]
            assert "firmware_write_width_unverified" in \
                readiness["passive_scheduling"]["applicable_blocker_codes"]
            assert "timeout_action_semantics_conflict" in \
                readiness["passive_scheduling"]["applicable_blocker_codes"]
            assert "timeout_action_semantics_conflict" not in \
                readiness["operating_mode_selection"]["applicable_blocker_codes"]
            assert "feed_in_limitation_mode_semantics_conflict" in \
                readiness["ac_power_regulation"]["applicable_blocker_codes"]
            assert "unbalanced_support_effectiveness_unverified" in \
                readiness["ac_power_regulation"]["applicable_blocker_codes"]
            assert "firmware_write_width_unverified" not in \
                readiness["ac_power_regulation"]["applicable_blocker_codes"]
            assert "restoration_order_physically_unverified" in \
                readiness["configuration_restoration"]["applicable_blocker_codes"]
            assert "independent_emoni_validation_pending" not in \
                readiness["configuration_restoration"]["applicable_blocker_codes"]
            assert any("Parallel Control 0x1035=0" in item for item in
                       readiness["ac_power_regulation"]["resolved_prerequisites"])

            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session", json={})).json()
            assert session["request_status"] == "success"
            assert session["session"]["original_ac_power_regulation"] == {
                "feed_in_limitation_mode": 0, "feed_in_power_limit_w": 0,
                "unbalanced_support": 1}
            assert session["session"]["ac_power_regulation_snapshot_sha256"]
            assert session["session"]["restoration_plan_preview"][
                "ac_power_regulation_restoration"]["original_values"][
                "unbalanced_support"] == 1

            ambiguous_mode = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_limitation_mode": 2,
                                 "feed_in_power_limit_w": 200}})).json()
            assert ambiguous_mode["request_status"] == "failure"
            assert "unresolved" in ambiguous_mode["error_message"] or \
                "bounds" in ambiguous_mode["error_message"]
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"energy_storage_mode": 4,
                                 "feed_in_limitation_mode": 1,
                                 "feed_in_power_limit_w": 200,
                                 "unbalanced_support": 0}})).json()
            assert proposed["request_status"] == "success"
            assert proposed["changed_values"]["feed_in_power_limit_w"] == 200
            bad_step = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_power_limit_w": 150}})).json()
            assert bad_step["request_status"] == "failure"
            assert "multiple of 100 W" in bad_step["error_message"]
            read_only_ac = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"pcc_power_bias_w": 10}})).json()
            assert read_only_ac["request_status"] == "failure"
            assert "read-only" in read_only_ac["error_message"].lower()
            unsupported_ac = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"pcc_purchase_control_enable": 1}})).json()
            assert unsupported_ac["request_status"] == "failure"
            assert "read-only" in unsupported_ac["error_message"].lower()

            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
            assert review["request_status"] == "success"
            payload = review["review"]
            assert set(payload["changed_categories"]) == {
                "operating_mode_selection", "ac_power_regulation"}
            by_type = {item["command_type"]: item for item in payload["commands"]}
            assert by_type["prepare_ac_feed_in_limit_block"]["register_address"] == 0x1023
            assert by_type["prepare_ac_feed_in_limit_block"]["register_width"] == 2
            assert by_type["prepare_ac_feed_in_limit_block"]["raw_encoded_words"] == [1, 2]
            assert by_type["prepare_unbalanced_support_mode"]["register_address"] == 0x1038
            assert by_type["prepare_unbalanced_support_mode"]["raw_encoded_words"] == [0]
            assert by_type["prepare_operating_mode_transition"]["raw_encoded_words"] == [4]
            assert all(item["executable"] is False for item in payload["commands"])
            assert "firmware_write_width_unverified" not in \
                payload["applicable_blocker_codes"]
            assert "feed_in_limitation_mode_semantics_conflict" in \
                payload["applicable_blocker_codes"]

            apply = await (await _phase2c_bound_apply_post(client, home.id, {})).json()
            assert apply["request_status"] == "failure"
            codes = {item["code"] for item in apply["blockers"]}
            assert "feed_in_limitation_mode_semantics_conflict" in codes
            assert "unbalanced_support_effectiveness_unverified" in codes
            assert "mode_peak_shaving_behavior_unverified" in codes
            assert "physical_command_gateway_not_deployed" not in codes
            assert "interactive_transport_execution_not_implemented" not in codes
            assert "operator_authorization_not_granted" in codes
            assert "firmware_write_width_unverified" not in codes
            assert apply["changed_categories"] == payload["changed_categories"]
            assert apply["executed"] is False and apply["physical_transmission"] is False

            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            ac_restore = restore["restoration_plan"]["ac_power_regulation_restoration"]
            assert ac_restore["original_values"]["unbalanced_support"] == 1
            assert ac_restore["original_values"]["feed_in_limitation_mode"] == 0
            actions = {item["action"] for item in ac_restore["candidates"]}
            assert "restore_feed_in_limitation_block_0x1023" in actions
            assert "restore_unbalanced_support_0x1038" in actions
            assert restore["executed"] is False and restore["physical_transmission"] is False
            assert all(item["code"] != "independent_emoni_validation_pending"
                       for item in restore["blockers"])
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end", json={})
        finally:
            await client.close()
    asyncio.run(run())

async def _phase2c_bound_apply_post(client, device_id, payload=None):
    """Test-only legacy request adapter; the server still requires real binding."""
    state = await (await client.get(
        f"/api/v1/ems/devices/{device_id}/control")).json()
    session = state.get("session") or {}
    review = session.get("last_review") or {}
    if not review.get("review_id"):
        reviewed = await client.post(
            f"/api/v1/ems/devices/{device_id}/control/review", json={})
        if reviewed.status == 200:
            data = await reviewed.json()
            if isinstance(data.get("state"), dict):
                state = data["state"]
            review = data.get("review") or review
            session = state.get("session") or session
    body = dict(payload or {})
    body.setdefault("expected_device_id", device_id)
    body.setdefault("expected_review_id", review.get("review_id"))
    body.setdefault("expected_session_id", session.get("session_id"))
    return await client.post(
        f"/api/v1/ems/devices/{device_id}/control/apply", json=body)
