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
    finally:
        store.close()


def _service(tmp_path):
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    production = tmp_path / "production.sqlite"
    now = datetime.now(timezone.utc) - timedelta(seconds=2)
    build_production_db(production, [home, lab], offsets=(0, 1),
                        start=now)
    _seed_control_evidence(production, home, now - timedelta(seconds=1))
    config = make_config(tmp_path, [home, lab])
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)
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
            assert categories["physical_command_gateway_not_deployed"] == "missing_implementation"
            assert categories["operator_authorization_not_granted"] == "missing_operator_authorization"
            assert categories["bms_charge_discharge_permission_unknown"] == "unverified_battery_permission"
            assert "not an established unconditional charging prohibition" in categories["bms_alarm_bit_meanings_missing"] if False else True
            alarm_detail = next(item["detail"] for item in state["restrictions"]
                                if item["code"] == "bms_alarm_bit_meanings_missing")
            assert "not an established" in alarm_detail
            assert "unconditional charging prohibition" in alarm_detail
            assert "delta" in json.dumps(state["confirmations"]).lower()

            # Labor remains forbidden.
            lab_state = await (await client.get(
                f"/api/v1/ems/devices/{lab.id}/control")).json()
            assert lab_state["control_allowed"] is False
            assert "Labor" in lab_state["control_forbidden_reason"]
            lab_session = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/session", json={})).json()
            assert lab_session["request_status"] == "failure"
            assert lab_session["error_category"] == "control_forbidden"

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

            apply = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/apply", json={})).json()
            assert apply["request_status"] == "failure"
            assert apply["error_category"] == "physical_execution_restricted"
            assert apply["executed"] is False
            assert apply["physical_transmission"] is False
            assert apply["blockers"]
            codes = {item["code"] for item in apply["blockers"]}
            assert "firmware_write_width_unverified" in codes
            assert "physical_command_gateway_not_deployed" in codes
            assert "operator_authorization_not_granted" in codes
            assert "audit_command_ids" in apply
            assert apply["electrical_before"]["timestamp"]

            restore = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore", json={})).json()
            assert restore["status"] == "PREPARED_RESTORATION_NOT_EXECUTED"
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
