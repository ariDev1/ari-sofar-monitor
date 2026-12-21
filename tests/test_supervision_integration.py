"""Offline integration tests for advisory/profile transfer, Emonio history and supervision."""
from __future__ import annotations

import asyncio
import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.profiles import (ControlProfileRepository,
                                        build_control_profile,
                                        build_reproduction_plan,
                                        compare_profiles,
                                        eligible_profile_propose_values)
from ari_sofar.emonio_live import EmonioLiveHistory, EmonioViewerApiSource
from ari_sofar.ems.analysis import build_frame
from ari_sofar.ems.config import EmsEmonioConfig
from ari_sofar.ems.models import Measurement
from ari_sofar.ems.regulation import (SupervisedRegulationConfig,
                                      SupervisedRegulationEngine)
from ari_sofar.web.keys import RUNTIME
from test_capability_completion_browser import _services_config
from test_emonio_viewer_api import _ViewerServer
from test_interactive_control import _service


def _set_mode_3(production, device_id):
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(production) as db:
        rows = db.execute(
            """SELECT v.value_id, v.value_json FROM auxiliary_values v
               JOIN auxiliary_blocks b ON b.block_id = v.block_id
               JOIN auxiliary_snapshots s ON s.snapshot_id = b.snapshot_id
               WHERE s.device_id=? AND b.parameter_id='energy_storage_mode'
               ORDER BY b.response_received_at DESC LIMIT 1""",
            (device_id,)).fetchall()
        assert rows
        value_id, value_json = rows[0]
        payload = json.loads(value_json)
        field = payload["fields"]["energy_storage_mode"]
        field["value"] = 3
        field["raw_words"] = [3]
        db.execute("UPDATE auxiliary_values SET value_json=? WHERE value_id=?",
                   (json.dumps(payload), value_id))
        db.execute(
            """UPDATE auxiliary_blocks SET response_received_at=?
               WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots
                                     WHERE device_id=?)""",
            (now, device_id))
        db.execute(
            """UPDATE auxiliary_snapshots SET started_at=?, completed_at=?
               WHERE device_id=? AND kind='diagnostics_passive_configuration'""",
            (now, now, device_id))
        db.commit()


async def _start_session(client, device_id, experiment="supervision-test"):
    response = await client.post(
        f"/api/v1/ems/devices/{device_id}/control/session",
        json={"operator": "synthetic-operator", "experiment_id": experiment})
    payload = await response.json()
    assert payload["request_status"] == "success", payload
    return payload


def test_advisory_proposal_transfer_to_existing_guarded_workflow(tmp_path):
    viewer = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.2))
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ems_config = _services_config(tmp_path, viewer.url, regulation_enabled=True)
    _set_mode_3(production, home.id)
    try:
        async def run():
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                advisory = await (await client.get(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
                assert advisory["enabled"] is True
                last = advisory["last_evaluation"]
                assert last["status"] == "proposal_ready", last
                assert last["blockers"] == []
                assert advisory["closed_loop"]["automatic_physical_execution"] is False
                assert advisory["closed_loop"]["requires_operator_transfer"] is True
                proposal = last["proposal"]
                assert proposal["change_requested"] is True
                assert proposal["target_kind"] == "aggregate_passive_schedule"
                assert -500 <= proposal["gdes_w"] <= 400
                assert -200 <= proposal["blo_w"] <= 400
                assert 0 <= proposal["bup_w"] <= 400
                body_values = last["control_proposal_body"]["values"]
                assert set(body_values) == {
                    "energy_storage_mode", "gdes_w", "blo_w", "bup_w"}
                assert body_values["energy_storage_mode"] == 3

                # No active session: transfer refused, nothing applied or written.
                refused = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={})
                assert refused.status == 409
                refused_payload = await refused.json()
                assert refused_payload["transferred"] is False
                assert refused_payload["physical_transmission"] is False
                assert refused_payload["error_category"] == "session_or_control_error"
                state = runtime.interactive_control.state(home.id)
                assert state["session"] is None
                assert state["physical_transmission"] is False

                # Create the existing owner-authorized session and transfer.
                await _start_session(client, home.id)
                transferred = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={})
                assert transferred.status == 200
                payload = await transferred.json()
                assert payload["request_status"] == "success", payload
                assert payload["transferred"] is True
                assert payload["physical_transmission"] is False
                assert payload["physical_write_capability"] is False
                assert payload["requires_review_apply"] is True
                assert payload["automatic_physical_execution"] is False
                assert payload["proposed_values"]["energy_storage_mode"] == 3
                assert payload["proposed_values"]["gdes_w"] == proposal["gdes_w"]
                assert payload["proposed_values"]["blo_w"] == proposal["blo_w"]
                assert payload["proposed_values"]["bup_w"] == proposal["bup_w"]
                state = runtime.interactive_control.state(home.id)
                assert state["session"]["proposed_values"]["gdes_w"] == proposal["gdes_w"]
                assert state["session"]["last_review"] is None
                assert state["session"].get("last_apply") is None
                service_status = runtime.supervised_regulation.status_payload(home.id)
                assert service_status["transfer_count"] >= 1
                assert service_status["last_transfer"]["success"] is True
                assert service_status["automatic_physical_execution"] is False

                # Review through the existing guarded workflow: no automatic apply.
                review = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/review",
                    json={})).json()
                assert review["request_status"] == "success", review
                assert any(item.get("register_address") == 0x1187
                           for item in review["review"]["commands"])
                assert runtime.interactive_control.state(home.id)["session"].get("last_apply") is None

                # Free-form transfer payload is refused.
                extra = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={"values": {"gdes_w": 0}})
                assert extra.status == 400
            finally:
                await client.close()

        asyncio.run(run())
    finally:
        viewer.close()


def test_advisory_blocks_stale_invalid_and_connection_loss_without_transfer(tmp_path):
    viewer = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.2))
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ems_config = _services_config(tmp_path, viewer.url, regulation_enabled=True)
    _set_mode_3(production, home.id)
    try:
        async def run():
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                await _start_session(client, home.id)
                # Stale independent Emonio sample blocks proposal/transfer.
                runtime.ems_config = replace(
                    runtime.ems_config,
                    emonio=replace(runtime.ems_config.emonio, max_age_s=0.0001))
                stale = await (await client.get(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
                assert stale["last_evaluation"]["status"] == "blocked"
                assert "independent_emonio_stale" in stale["last_evaluation"]["blockers"]
                refused = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={})
                assert refused.status == 409
                assert (await refused.json())["error_category"] == "advisory_not_ready"

                # Invalid quality blocks explicitly.
                runtime.ems_config = replace(
                    runtime.ems_config,
                    emonio=replace(runtime.ems_config.emonio, max_age_s=30.0))
                viewer.payloads["/api/v1/devices/emonio-test"]["quality"] = "INVALID"
                invalid = await (await client.get(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
                assert invalid["last_evaluation"]["status"] == "blocked"
                assert "independent_emonio_invalid" in invalid["last_evaluation"]["blockers"]

                # Connection loss: explicit viewer unavailable blocker.
                viewer.close()
                lost = await (await client.get(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation")).json()
                assert lost["last_evaluation"]["status"] == "blocked"
                assert "independent_emonio_required_unavailable" in \
                    lost["last_evaluation"]["blockers"]
                live = await (await client.get("/api/v1/emonio/live")).json()
                assert live["status"] == "viewer_unavailable"
                assert live["fresh"] is False
                history = await (await client.get(
                    "/api/v1/emonio/history",
                    params={"start": (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
                            "end": (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()})).json()
                assert history["status"] == "viewer_unavailable"
                assert history["fresh"] is False
                state = runtime.interactive_control.state(home.id)
                assert state["session"].get("last_apply") is None
                refused = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={})
                assert refused.status == 409
            finally:
                await client.close()

        asyncio.run(run())
    finally:
        # viewer.close() is idempotent enough for this test teardown guard
        try:
            viewer.close()
        except Exception:
            pass


def test_regulation_engine_blocks_active_fault_and_bms_protection_and_clamps_bounds():
    base = datetime.now(timezone.utc)
    channels = {
        "pcc_active_power_total": {"value": 200.0, "unit": "W",
                                     "quality": "valid", "observed_at": base.isoformat()},
        "energy_management_mode": {"value": 3, "unit": "mode",
                                   "quality": "valid", "observed_at": base.isoformat()},
        "emonio_total_active_power_w": {"value": -180.0, "unit": "W",
                                        "quality": "valid", "observed_at": base.isoformat()},
    }
    frame = build_frame(
        device_id="inverter_home", device_name="ARI", source="test",
        channels=channels, reference_time=base.isoformat(),
        generated_at=base.isoformat(), validation_options={"max_age_s": 60})
    frame.metadata["independent_emonio"] = {
        "status": "available", "fresh": True, "source": "emonio_viewer_live_api"}
    frame.measurements["fault_indicators"] = Measurement(
        name="fault_indicators", value={"active": ["F1"], "unknown_active": []},
        unit="flags", quality="valid", source="test")
    engine = SupervisedRegulationEngine(SupervisedRegulationConfig(
        enabled=True, require_independent_emonio=True, required_operating_mode=3))
    active_fault = engine.evaluate(frame, limits={"max_charge_w": 1000,
                                                   "max_discharge_w": 1000},
                                   now_monotonic=10.0)
    assert active_fault["status"] == "blocked"
    assert "active_fault_or_warning" in active_fault["blockers"]

    frame.measurements["fault_indicators"] = Measurement(
        name="fault_indicators", value={"active": [], "unknown_active": []},
        unit="flags", quality="valid", source="test")
    frame.measurements["bms_alarm_raw"] = Measurement(
        name="bms_alarm_raw",
        value={"protection_bits": [{"field": "bms_protection_0", "bit": 1}]},
        unit="flags", quality="valid", source="test")
    bms_blocked = engine.evaluate(frame, limits={"max_charge_w": 1000,
                                                 "max_discharge_w": 1000},
                                  now_monotonic=20.0)
    assert bms_blocked["status"] == "blocked"
    assert "bms_protection_active" in bms_blocked["blockers"]

    frame.measurements.pop("bms_alarm_raw")
    ready = engine.evaluate(frame, limits={"max_charge_w": 1000,
                                           "max_discharge_w": 1000},
                            now_monotonic=30.0)
    assert ready["status"] == "proposal_ready"
    proposal = ready["proposal"]
    assert -200 <= proposal["blo_w"] <= 400
    assert 0 <= proposal["bup_w"] <= 400
    assert -500 <= proposal["gdes_w"] <= 400
    assert proposal["blo_w"] == -200
    assert proposal["bup_w"] == 400


def test_profile_transfer_into_existing_guarded_workflow_and_blockers(tmp_path):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    state = manager.state(home.id)
    target_state = copy.deepcopy(state)
    for item in target_state["parameters"]:
        if item["key"] == "energy_storage_mode":
            item["actual_physical_value"] = 3
            item["actual_raw_words"] = [3]
        elif item["key"] == "bup_w":
            item["actual_physical_value"] = 120
            item["actual_raw_words"] = [0, 120]
    target = build_control_profile(target_state, name="profile-target",
                                   label="Profile target")
    repo = ControlProfileRepository(Path(runtime.queries.path).with_name(
        "ari-sofar-control-profiles"))
    repo.save(target)
    blocked_state = copy.deepcopy(target_state)
    for item in blocked_state["parameters"]:
        if item["key"] == "timeout_s":
            item["actual_physical_value"] = 30
            item["actual_raw_words"] = [30]
        elif item["key"] == "allowed_feed_in_w":
            item["actual_physical_value"] = 100
            item["actual_raw_words"] = [0, 100]
        elif item["key"] == "allowed_grid_import_w":
            item["actual_physical_value"] = 200
            item["actual_raw_words"] = [0, 200]
    for item in blocked_state["ac_power_regulation"]:
        if item["key"] == "pcc_power_bias_w":
            item["actual_physical_value"] = 50
            item["actual_raw_words"] = [50]
        elif item["key"] == "feed_in_limitation_mode":
            item["actual_physical_value"] = 2
            item["actual_raw_words"] = [2]
    blocked_target = build_control_profile(blocked_state, name="profile-blocked")
    repo.save(blocked_target)
    values, errors = eligible_profile_propose_values(
        target, build_control_profile(state, name="current"))
    assert errors == []
    assert values == {"energy_storage_mode": 3, "gdes_w": 0, "blo_w": 100,
                      "bup_w": 120}
    blocked_values, blocked_errors = eligible_profile_propose_values(
        blocked_target, build_control_profile(state, name="current"))
    assert blocked_values is None
    assert any("profile_has_blocked_changes" in item for item in blocked_errors)
    assert any("timeout_s" in item and "watchdog" in item for item in blocked_errors)
    assert any("allowed_feed_in_w" in item and
               "extended_passive_sign_scope" in item for item in blocked_errors)
    assert any("allowed_grid_import_w" in item and
               "extended_passive_sign_scope" in item for item in blocked_errors)
    assert any("pcc_power_bias_w" in item and "0x1069" in item for item in blocked_errors)
    assert any("feed_in_limitation_mode" in item and
               "feed_in_mode_2_3_revision_conflict" in item for item in blocked_errors)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            no_session = await client.post(
                f"/api/v1/control/profiles/profile-target/reproduce/transfer",
                params={"device_id": home.id}, json={})
            assert no_session.status == 409
            assert (await no_session.json())["error_category"] == "session_or_control_error"
            await _start_session(client, home.id, experiment="profile-transfer")
            transferred = await client.post(
                f"/api/v1/control/profiles/profile-target/reproduce/transfer",
                params={"device_id": home.id}, json={})
            assert transferred.status == 200
            payload = await transferred.json()
            assert payload["transferred"] is True
            assert payload["physical_transmission"] is False
            assert payload["requires_review_apply"] is True
            assert payload["proposed_values"]["energy_storage_mode"] == 3
            assert payload["proposed_values"]["bup_w"] == 120
            session = manager.state(home.id)["session"]
            assert session["proposed_values"]["energy_storage_mode"] == 3
            assert session["proposed_values"]["bup_w"] == 120
            assert session.get("last_apply") is None
            review = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review",
                json={})).json()
            assert review["request_status"] == "success"
            assert review["review"]["status"] in (
                "prepared_review_only", "authorized_review_available")
            blocked = await client.post(
                "/api/v1/control/profiles/profile-blocked/reproduce/transfer",
                params={"device_id": home.id}, json={})
            assert blocked.status == 409
            blocked_payload = await blocked.json()
            assert blocked_payload["error_category"] == "profile_not_transferable"
            assert any("timeout_s" in item for item in blocked_payload["blockers"])
            for field in ("allowed_feed_in_w", "allowed_grid_import_w",
                          "pcc_power_bias_w", "feed_in_limitation_mode"):
                assert any(field in item for item in blocked_payload["blockers"]), field
        finally:
            await client.close()

    asyncio.run(run())


def test_emonio_live_history_dedupe_stale_quality_and_api_window(tmp_path):
    now = datetime.now(timezone.utc)
    viewer = _ViewerServer(timestamp=now - timedelta(seconds=0.2))
    history = EmonioLiveHistory(max_samples=10)
    source = EmonioViewerApiSource(viewer_url=viewer.url,
                                   device_id="emonio-test", max_age_s=10)
    result = source.read(now=(now).isoformat())
    assert result["metadata"]["status"] == "available"
    assert history.record(result, recorded_at=now.isoformat()) is True
    assert history.record(result, recorded_at=now.isoformat()) is False
    assert history.sample_count == 1
    # Stale sample updates status but never appends a point.
    stale_result = source.read(now=(now + timedelta(seconds=60)).isoformat())
    assert stale_result["metadata"]["status"] == "stale"
    assert history.record(stale_result, recorded_at=now.isoformat()) is False
    assert history.sample_count == 1
    assert history.last_status["status"] == "stale"
    query = history.query(start=(now - timedelta(seconds=5)).isoformat(),
                          end=(now + timedelta(seconds=5)).isoformat(),
                          channels=["emonio_total_active_power_w"])
    assert query["sample_count"] == 1
    assert list(query["series"]) == ["emonio_total_active_power_w"]
    point = query["series"]["emonio_total_active_power_w"]["points"][0]
    assert point["value"] == 102.5
    assert point["provenance"]["mapped_phase"] == "TOTAL"

    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ems_config = _services_config(tmp_path, viewer.url, regulation_enabled=False)
    try:
        async def run():
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                live = await (await client.get("/api/v1/emonio/live")).json()
                assert live["status"] == "available"
                start = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
                end = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
                payload = await (await client.get("/api/v1/emonio/history", params={
                    "start": start, "end": end,
                    "channels": "emonio_total_active_power_w,emonio_l1_active_power_w"})).json()
                assert payload["contract"] == "emonio_live_history_v1"
                assert payload["enabled"] is True
                assert payload["sample_count"] >= 1
                assert set(payload["series"]) <= {
                    "emonio_total_active_power_w", "emonio_l1_active_power_w"}
                assert payload["metadata"]["phase_mapping"] == {"A": "L1", "B": "L2", "C": "L3"}
                assert payload["metadata"]["independent_measurement_source"] is True
                bad = await client.get("/api/v1/emonio/history", params={
                    "start": "not-a-time", "end": end})
                assert bad.status == 400
                too_wide = await client.get("/api/v1/emonio/history", params={
                    "start": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
                    "end": end})
                assert too_wide.status == 400
                bad_channel = await client.get("/api/v1/emonio/history", params={
                    "start": start, "end": end, "channels": "pcc_active_power_total_w"})
                assert bad_channel.status == 400
            finally:
                await client.close()

        asyncio.run(run())
    finally:
        viewer.close()


def test_supervision_service_rate_limit_history_and_no_auto_execution(tmp_path):
    viewer = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.2))
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ems_config = _services_config(tmp_path, viewer.url, regulation_enabled=True)
    _set_mode_3(production, home.id)
    service = runtime.supervised_regulation
    clock = [100.0]
    service.clock = lambda: clock[0]
    try:
        first = service.evaluate_device(home, now=datetime.now(timezone.utc).isoformat())
        assert first["status"] == "proposal_ready", first
        assert first["proposal"]["rate_limited_this_evaluation"] is False
        assert first["evaluation_sequence"] == 1
        assert first["closed_loop"]["automatic_physical_execution"] is False
        assert first["closed_loop"]["requires_operator_transfer"] is True
        assert runtime.interactive_control.state(home.id)["session"] is None
        clock[0] = 100.5  # within configured min interval
        second = service.evaluate_device(home, now=datetime.now(timezone.utc).isoformat())
        assert second["status"] == "proposal_ready"
        assert second["proposal"]["rate_limited_this_evaluation"] is True
        assert second["proposal"]["gdes_w"] == first["proposal"]["gdes_w"]
        assert second["evaluation_sequence"] == 2
        status = service.status_payload(home.id)
        assert status["evaluation_count"] == 2
        assert len(status["evaluation_history"]) == 2
        assert status["automatic_physical_execution"] is False
        assert status["transfer_count"] == 0
        assert runtime.interactive_control.state(home.id)["session"] is None
        assert runtime.interactive_control.state(home.id)["physical_transmission"] is False
    finally:
        viewer.close()


def test_unresolved_candidate_writes_remain_blocked_across_inventory_profiles_and_control(
        tmp_path):
    from ari_sofar.control.inventory import control_function_inventory
    from test_control_profiles import _state as profile_state

    inventory = control_function_inventory()
    assert inventory["write_authority_granted"] is False
    entries = {item["id"]: item for item in inventory["entries"]}
    pcc = entries["pcc_power_bias"]
    assert pcc["command_id"] is None
    assert pcc["software_implemented"] is False
    assert pcc["physical_execution"] == "blocked"
    assert "capability_mask_declares_unsupported" in pcc["blockers"]
    assert "write_not_implemented" in pcc["blockers"]
    assert "0x1069" in pcc["exact_outstanding_blocker"]
    resolutions = inventory["question_resolutions"]
    assert resolutions["pcc_power_bias"]["decision"] == "blocked_read_only_calibration"
    assert resolutions["pcc_power_bias"]["physical_execution_blocked"] is True

    watchdog = entries["passive_watchdog_fallback"]
    assert watchdog["command_id"] is None
    assert watchdog["software_implemented"] is False
    assert watchdog["physical_execution"] == "blocked"
    assert set(watchdog["registers"]) == {"0x1184/2", "0x1185/1"}
    assert "fallback_action_1_semantics_unresolved" in watchdog["blockers"]
    assert "watchdog_refresh_cadence_unverified" in watchdog["blockers"]
    assert "write_not_implemented" in watchdog["blockers"]

    extended = entries["passive_schedule_extended"]
    assert extended["physical_execution"] == "blocked"
    assert "0x118D/2" in extended["registers"] and "0x118F/2" in extended["registers"]
    assert "extended_passive_sign_scope_unresolved" in extended["blockers"]
    assert "ten_word_fc16_grouping_order_unverified" in extended["blockers"]
    assert "0x118D/0x118F" in extended["exact_outstanding_blocker"]

    feed = entries["feed_in_limitation"]
    assert "only_modes_0_1_reviewed_2_3_blocked" in feed["blockers"]
    assert "modes 2/3" in feed["exact_outstanding_blocker"]
    assert resolutions["feed_in_regulation"]["blockers"].count(
        "modes_2_3_revision_conflict") == 1

    from ari_sofar.control.profiles import eligible_profile_propose_values
    current = build_control_profile(profile_state(), name="current")
    target_state = profile_state()
    mutations = {
        "timeout_s": (30, [30]),
        "timeout_action": (1, [1]),
        "allowed_feed_in_w": (100, [0, 100]),
        "allowed_grid_import_w": (200, [0, 200]),
    }
    for item in target_state["parameters"]:
        if item["key"] in mutations:
            value, raw = mutations[item["key"]]
            item["actual_physical_value"] = value
            item["actual_raw_words"] = raw
    for item in target_state["ac_power_regulation"]:
        if item["key"] == "pcc_power_bias_w":
            item["actual_physical_value"] = 50
            item["actual_raw_words"] = [50]
        elif item["key"] == "feed_in_limitation_mode":
            item["actual_physical_value"] = 2
            item["actual_raw_words"] = [2]
    target = build_control_profile(target_state, name="blocked-candidates")
    plan = build_reproduction_plan(target, current)
    assert plan["steps"] == []
    blocked = {item["field"]: item for item in plan["blocked_changes"]}
    for field in ("timeout_s", "timeout_action", "allowed_feed_in_w",
                  "allowed_grid_import_w", "pcc_power_bias_w",
                  "feed_in_limitation_mode"):
        assert field in blocked, field
    assert "watchdog" in blocked["timeout_s"]["blocked_reason"]
    assert "action1" in blocked["timeout_action"]["blocked_reason"]
    assert "extended_passive_sign_scope" in blocked["allowed_feed_in_w"]["blocked_reason"]
    assert "extended_passive_sign_scope" in blocked["allowed_grid_import_w"]["blocked_reason"]
    assert "0x1069" in blocked["pcc_power_bias_w"]["blocked_reason"]
    assert "feed_in_mode_2_3_revision_conflict" in blocked["feed_in_limitation_mode"]["blocked_reason"]
    values, errors = eligible_profile_propose_values(target, current, plan=plan)
    assert values is None
    assert "profile_has_blocked_changes" in errors

    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            params = {item["key"]: item for item in state["parameters"]}
            for key in ("allowed_feed_in_w", "allowed_grid_import_w",
                        "timeout_action"):
                assert params[key]["read_only"] is True, key
                assert params[key]["proposal_editable"] is False, key
            ac = {item["key"]: item for item in state["ac_power_regulation"]}
            assert ac["pcc_power_bias_w"]["read_only"] is True
            assert ac["pcc_power_bias_w"]["proposal_editable"] is False
            assert [choice["value"] for choice in
                    ac["feed_in_limitation_mode"]["choices"]] == [0, 1]
            readiness = {item["category"]: item for item in state["command_readiness"]}
            for code in ("timeout_action_semantics_conflict",
                         "allowed_feed_in_import_semantics_conflict",
                         "firmware_write_width_unverified"):
                assert code in readiness["passive_scheduling"][
                    "applicable_blocker_codes"], code
            assert "feed_in_limitation_mode_semantics_conflict" in \
                readiness["ac_power_regulation"]["applicable_blocker_codes"]
            assert all(not item["command_availability"]["physical_executable"]
                       for item in ac.values())
            await _start_session(client, home.id, experiment="blocked-candidates")
            for values in (
                    {"pcc_power_bias_w": 50},
                    {"allowed_feed_in_w": 100},
                    {"allowed_grid_import_w": 200},
                    {"timeout_action": 1},
                    {"feed_in_limitation_mode": 2,
                     "feed_in_power_limit_w": 200}):
                refused = await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/propose",
                    json={"values": values})
                payload = await refused.json()
                assert payload["request_status"] == "failure", values
                assert payload["state"]["session"]["proposed_values"].get(
                    next(iter(values))) not in values.values() or \
                    payload["errors"]
            assert runtime.interactive_control.state(home.id)["session"].get(
                "last_apply") is None
        finally:
            await client.close()

    asyncio.run(run())


def test_supervision_transfer_rejection_restoration_and_interrupted_session(
        tmp_path):
    viewer = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.2))
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    runtime.ems_config = _services_config(tmp_path, viewer.url, regulation_enabled=True)
    _set_mode_3(production, home.id)
    try:
        async def run():
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                await _start_session(client, home.id, experiment="transfer-rejection")
                transferred = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={})
                assert transferred.status == 200
                payload = await transferred.json()
                assert payload["transferred"] is True
                assert payload["physical_transmission"] is False
                session = runtime.interactive_control.state(home.id)["session"]
                assert session["proposed_values"]["energy_storage_mode"] == 3

                # Guarded review is prepared; apply is rejected without explicit
                # physical authorization and never claims a transmission.
                review = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/review",
                    json={})).json()
                assert review["request_status"] == "success", review
                assert any(item.get("command_category") == "passive_scheduling"
                           for item in review["review"]["commands"])
                rejected = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/apply",
                    json={})).json()
                assert rejected["request_status"] == "failure"
                assert rejected["executed"] is False
                assert rejected["physical_transmission"] is False
                codes = {item["code"] for item in rejected.get("blockers") or []}
                assert "operator_authorization_not_granted" in codes
                session = runtime.interactive_control.state(home.id)["session"]
                assert session.get("last_apply") is not None
                assert session["last_apply"].get("physical_transmission") is False

                # Zero-transmission restoration closes safely without authorization
                # revalidation or any physical write.
                restored = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/restore",
                    json={})).json()
                assert restored["request_status"] == "success", restored
                assert restored["status"] == "ALREADY_ORIGINAL_NO_WRITE"
                assert restored["executed"] is False
                assert restored["physical_transmission"] is False
                assert restored["zero_physical_transmissions"] is True
                assert restored["blockers"] == []

                # Interrupted session: end with staged proposal only; no writes,
                # and later transfer is refused because no session exists.
                ended = await (await client.post(
                    f"/api/v1/ems/devices/{home.id}/control/session/end",
                    json={})).json()
                assert ended["request_status"] == "success", ended
                state = runtime.interactive_control.state(home.id)
                assert state["session"] is None
                assert state["physical_transmission"] is False
                refused = await client.post(
                    f"/api/v1/ems/devices/{home.id}/supervised-regulation/transfer",
                    json={})
                assert refused.status == 409
                assert (await refused.json())["error_category"] == "session_or_control_error"
                final_state = await (await client.get(
                    f"/api/v1/ems/devices/{home.id}/control")).json()
                assert final_state["session"] is None
            finally:
                await client.close()

        asyncio.run(run())
    finally:
        viewer.close()
