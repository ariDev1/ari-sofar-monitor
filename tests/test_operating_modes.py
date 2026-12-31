"""Targeted operating-mode applicability matrix and backend enforcement tests."""
from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.capabilities import resolve_control_capabilities
from ari_sofar.web.keys import RUNTIME

from test_multidevice_control import _device
from test_unbalanced_support_physical import (
    DummyOwnership, FakeFeedInLimitClient, RecordingAcquisitionControl,
    _gateway_status_rules, _make_physical_service,
    _seed_energy_storage_mode, _seed_zero_schedule, _write_authorization,
)


def _functions(caps):
    return {item["id"]: item for item in caps["functions"]}


def test_operating_mode_matrix_distinguishes_all_required_statuses():
    device = _device(None)
    caps_self_use = resolve_control_capabilities(device, current_operating_mode=0)
    caps_passive = resolve_control_capabilities(device, current_operating_mode=3)
    caps_unknown = resolve_control_capabilities(device, current_operating_mode=4)

    self_use = _functions(caps_self_use)
    passive = _functions(caps_passive)
    unknown = _functions(caps_unknown)

    # Self-use: commissioned/applicable AC regulation functions; Passive
    # schedule is not applicable; Unbalanced Support remains uncommissioned.
    assert caps_self_use["current_operating_mode"] == 0
    for key in ("reactive_power_target", "power_factor_target",
                "active_output_limit", "active_input_limit"):
        assert self_use[key]["operating_mode_status"] == "applicable", key
    for key in ("gdes", "blo", "bup"):
        assert self_use[key]["operating_mode_status"] == "not_applicable"
    assert self_use["extended_passive_schedule"]["operating_mode_status"] == (
        "unsupported")
    assert self_use["unbalanced_support"]["operating_mode_status"] == (
        "awaiting_physical_commissioning")
    # Without a gateway capability probe in this unit call, feed-in remains
    # unavailable until deployed gateway support is supplied; with gateway
    # support it is commissioned and applicable in Self-use.
    assert self_use["feed_in_limit"]["operating_mode_status"] == (
        "awaiting_physical_commissioning")
    gateway_commands = {
        "feed_in_limit": {"available": True, "status": "verified_supported",
                          "reason": None, "observed_at": None,
                          "gateway_rule": {"register_address": 0x1023,
                                           "width": 2, "function_code": 16}},
        "remote_on_off": {"available": True, "status": "verified_supported",
                          "reason": None, "observed_at": None,
                          "gateway_rule": {"register_address": 0x1104,
                                           "width": 1, "function_code": 16}}}
    caps_self_use_gateway = resolve_control_capabilities(
        device, gateway_commands=gateway_commands, current_operating_mode=0)
    gateway_functions = _functions(caps_self_use_gateway)
    assert gateway_functions["feed_in_limit"]["operating_mode_status"] == "applicable"
    assert gateway_functions["feed_in_limit"]["physical_command_verified"] is True
    assert gateway_functions["feed_in_limit"]["restoration_verified"] is True
    assert gateway_functions["remote_on_off"]["operating_mode_status"] == "applicable"
    assert gateway_functions["remote_on_off"]["physical_command_verified"] is True
    assert gateway_functions["remote_on_off"]["restoration_verified"] is True

    # Passive: Gdes/Blo/Bup applicable. Exact ARI 2026-12-30 evidence makes
    # power-factor verified and feed-in a qualified experimental capability;
    # reactive-Q/active limits, unbalanced support and remote on/off remain
    # unverified/fail-closed. Extended ten-word scheduling is unsupported.
    assert caps_passive["current_operating_mode"] == 3
    for key in ("gdes", "blo", "bup"):
        assert passive[key]["operating_mode_status"] == "applicable"
    for key in ("reactive_power_target", "active_output_limit",
                "active_input_limit", "unbalanced_support", "remote_on_off"):
        assert passive[key]["operating_mode_status"] == (
            "applicability_not_verified"), key
    assert passive["power_factor_target"]["operating_mode_status"] == "applicable"
    assert passive["power_factor_target"]["physical_command_verified"] is True
    assert passive["power_factor_target"]["operating_mode_qualification"][
        "electrical_effectiveness_verified"] is True
    assert passive["feed_in_limit"]["operating_mode_status"] == (
        "awaiting_physical_commissioning")
    caps_passive_gateway = resolve_control_capabilities(
        device, gateway_commands=gateway_commands, current_operating_mode=3)
    passive_gateway = _functions(caps_passive_gateway)
    assert passive_gateway["feed_in_limit"]["operating_mode_status"] == "applicable"
    assert passive_gateway["feed_in_limit"]["physical_command_verified"] is True
    feed_qualification = passive_gateway["feed_in_limit"][
        "operating_mode_qualification"]
    assert feed_qualification["experimental"] is True
    assert feed_qualification["electrical_effectiveness_verified"] is False
    assert passive["extended_passive_schedule"]["operating_mode_status"] == (
        "unsupported")

    # Labor identity must never inherit ARI Passive evidence.
    lab = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        gateway_channel="inverter_2",
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block",
            "feed_in_limit", "remote_on_off"))
    lab_passive = _functions(resolve_control_capabilities(
        lab, gateway_commands=gateway_commands, current_operating_mode=3))
    for key in ("power_factor_target", "feed_in_limit",
                "reactive_power_target", "active_output_limit",
                "active_input_limit"):
        assert lab_passive[key]["operating_mode_status"] == (
            "applicability_not_verified"), key
    assert lab_passive["power_factor_target"]["physical_command_verified"] is False
    assert lab_passive["feed_in_limit"]["physical_command_verified"] is False

    # Unverified/other mode fails closed for everything except mode selection.
    for key in ("gdes", "reactive_power_target", "power_factor_target",
                "active_output_limit", "active_input_limit",
                "unbalanced_support", "feed_in_limit", "remote_on_off"):
        assert unknown[key]["operating_mode_status"] == (
            "applicability_not_verified"), key

    matrix = caps_self_use["operating_mode_compatibility"]
    assert matrix["schema"] == "operating_mode_compatibility_v1"
    assert matrix["current_mode"] == 0
    assert matrix["current_mode_verified"] is True
    mode_defs = {item["value"]: item for item in matrix["modes"]}
    assert mode_defs[0]["offered"] is True and mode_defs[3]["offered"] is True
    assert mode_defs[4]["offered"] is True
    # Reviewed ARI/Labor identity with operating_mode commissioned supports
    # Mode 4 selection/restoration independently from threshold modification.
    assert mode_defs[4]["commissioned"] is True
    for value in (1, 2):
        assert mode_defs[value]["offered"] is False
        assert mode_defs[value]["manual_reference"].startswith(
            "HYD manual V13.2")
        assert mode_defs[value]["manual_behavior"]
        assert mode_defs[value]["evidence_gaps"]
    assert mode_defs[4]["manual_reference"].startswith("HYD manual V13.2")
    assert mode_defs[4]["manual_behavior"]
    assert mode_defs[4]["evidence_gaps"]
    assert "0x1113-0x112F" in mode_defs[1]["evidence_gaps"]
    assert "0x1112" in mode_defs[2]["evidence_gaps"]
    assert "0x1134/0x1135" in mode_defs[4]["evidence_gaps"]
    assert set(matrix["status_labels"]) == {
        "applicable", "not_applicable", "applicability_not_verified",
        "awaiting_physical_commissioning", "unsupported"}
    assert matrix["functions"] and matrix["commands"]
    assert self_use["feed_in_limit"]["software_implemented"] is True
    assert self_use["feed_in_limit"]["gateway_capability_available"] is False
    assert self_use["feed_in_limit"]["operating_mode_applicability_verified"] is True
    assert self_use["feed_in_limit"]["physical_commissioning_completed"] is True
    assert self_use["feed_in_limit"]["active_authorization_available"] is False


def test_operating_mode_matrix_reports_unsupported_device_or_firmware():
    disabled = _device(None, control_enabled=False,
                       control_disabled_reason="disabled by operator")
    functions = _functions(resolve_control_capabilities(
        disabled, current_operating_mode=3))
    assert functions["gdes"]["operating_mode_status"] == "unsupported"
    functions = _functions(resolve_control_capabilities(
        disabled, current_operating_mode=0))
    for key in ("reactive_power_target", "feed_in_limit"):
        assert functions[key]["operating_mode_status"] == "unsupported", key

    # Mask-unsupported register remains explicitly unsupported.
    evidence = {
        "capability_evidence": {
            "config_basic_mask": {"words": [
                0xFFFF & ~(1 << ((0x1038 - 0x1000) - 48)),
                0xFFFF, 0xFFFF, 0xFFFF]},
        },
    }
    masked = resolve_control_capabilities(
        _device(None), evidence, current_operating_mode=0)
    assert _functions(masked)["unbalanced_support"]["operating_mode_status"] == (
        "unsupported")


def test_feed_in_limit_apply_in_ari_qualified_experimental_passive_mode(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_energy_storage_mode(production, home.id, 3)
    auth_path = _write_authorization(
        tmp_path, authorization_id="feed-in-passive-mode-check",
        allowed_commands=[{
            "kind": "feed_in_limit", "register_address": 0x1023,
            "width": 2, "function_code": 16,
            "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}}])
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = _gateway_status_rules
    manager.physical_authorization_path = auth_path
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["control_capabilities"][
                "operating_mode_compatibility"]["current_mode"] == 3
            functions = {item["id"]: item for item in state[
                "control_capabilities"]["operating_mode_compatibility"]["functions"]}
            assert functions["feed_in_limit"]["status"] == "applicable"
            qualification = functions["feed_in_limit"][
                "operating_mode_qualification"]
            assert qualification["experimental"] is True
            assert qualification["electrical_effectiveness_verified"] is False
            assert "not proven curtailment" in qualification["note"]
            assert state["feed_in_limit_control"][
                "physical_command_verified"] is True
            assert state["feed_in_limit_control"]["bounds"] == {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}
            assert state["feed_in_limit_control"]["field_bounds_source"] == (
                "active_authorization_scope")
            assert state["feed_in_limit_control"]["authorized_bounds"] == {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}
            setup = state["manual_research"]["authorization_setup"]
            assert setup["feed_in_limit"][
                "operating_mode_applicability_verified"] is True
            assert setup["feed_in_limit"][
                "operating_mode_qualification"]["experimental"] is True
            assert setup["feed_in_limit"]["bounds"][
                "feed_in_power_limit_w"] == [0, 500]
            assert functions["gdes"]["status"] == "applicable"
            session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "feed-mode-check"})).json()
            assert session["request_status"] == "success", session
            proposed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/propose",
                json={"values": {"feed_in_limitation_mode": 1,
                                 "feed_in_power_limit_w": 0}})).json()
            assert proposed["request_status"] == "success", proposed
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/review", json={})
            applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
            assert applied["request_status"] == "success", applied
            assert applied["readback"]["match"] is True
            assert fake_client.writes[-1] == (0x1023, [1, 0])
            warning_codes = {item["code"] for item in (
                (applied.get("preflight") or {}).get("warnings") or [])}
            assert "feed_in_limit_passive_electrical_effectiveness_unverified" in warning_codes
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert fake_client.writes[-1] == (0x1023, [0, 0])
            await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})
        finally:
            await client.close()
    asyncio.run(run())


@pytest.mark.parametrize(
    ("device_id", "firmware", "protocol_version"),
    (("inverter_home", "V120005", "01.36"),
     ("inverter_lab", "V112351", "01.08")))
def test_mode4_selection_and_persistent_threshold_authorization_are_independent(
        device_id, firmware, protocol_version):
    from dataclasses import replace

    base = _device(
        None, device_id=device_id, name=device_id,
        firmware=firmware, protocol_version=protocol_version,
        transport="remote_rtu", gateway_channel="inverter_1",
        control_enabled=True,
        control_commissioned_commands=("operating_mode", "passive_schedule"))
    mode_only = resolve_control_capabilities(
        base, current_operating_mode=4)
    compat = mode_only["operating_mode_compatibility"]
    assert compat["peak_shaving_mode_4_supported"] is True
    assert compat["allowed_operating_modes"] == [0, 3, 4]
    mode4 = next(item for item in compat["modes"] if item["value"] == 4)
    assert mode4["offered"] is True and mode4["commissioned"] is True
    threshold = next(item for item in mode_only["functions"]
                     if item["id"] == "peak_shaving_thresholds")
    assert threshold["commissioned"] is False
    assert threshold["available"] is False

    accepted = replace(
        base,
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "peak_shaving_thresholds"),
        control_peak_shaving_persistent_configuration_accepted=True,
        control_peak_shaving_decision_reference="LABOR-DEC-PEAK-20261223")
    gateway = {
        "peak_shaving_thresholds": {
            "available": True, "status": "verified_supported",
            "reason": None, "observed_at": None,
            "gateway_rule": {"register_address": 0x1130, "width": 4,
                             "function_code": 16}},
    }
    with_threshold = resolve_control_capabilities(
        accepted, current_operating_mode=0, gateway_commands=gateway)
    threshold_accepted = next(item for item in with_threshold["functions"]
                              if item["id"] == "peak_shaving_thresholds")
    assert threshold_accepted["commissioned"] is True
    assert threshold_accepted["available"] is True
    assert with_threshold["operating_mode_compatibility"][
        "peak_shaving_mode_4_supported"] is True

    # Persistent threshold enablement does not implicitly commission mode 4
    # when operating_mode itself is not commissioned.
    threshold_only = replace(accepted, control_commissioned_commands=(
        "passive_schedule", "peak_shaving_thresholds"))
    caps_threshold_only = resolve_control_capabilities(
        threshold_only, current_operating_mode=0, gateway_commands=gateway)
    assert caps_threshold_only["operating_mode_compatibility"][
        "peak_shaving_mode_4_supported"] is False
    assert caps_threshold_only["operating_mode_compatibility"][
        "allowed_operating_modes"] == [0, 3]
    threshold_only_fn = next(
        item for item in caps_threshold_only["functions"]
        if item["id"] == "peak_shaving_thresholds")
    assert threshold_only_fn["available"] is True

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
