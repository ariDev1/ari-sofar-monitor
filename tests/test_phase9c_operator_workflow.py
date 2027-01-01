"""Phase 9C operator workflow regressions (synthetic fixtures only).

These tests reproduce defects preventing the documented Viewer/EMS operator
workflow: configured Fixed Passive references could not be activated, saving
a new desired reference while active caused supervision to yield to manual
ownership, and the active operator status did not surface the EMS manual
handover requirement.  No production configuration, service, database,
gateway, serial port or inverter is accessed.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_MANUAL_OWNERSHIP,
    STATE_MONITORING, encode_schedule,
)
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, _controller, _write_controller_config,
)
from test_phase9b_lifecycle import (
    _exact_ari_harness, _integrated, _post,
)


def _changed_profile():
    return {
        "mode": 3,
        "gdes_w": -50,
        "blo_w": 150,
        "bup_w": 350,
        "timeout_s": 0,
        "timeout_action": 0,
    }


def _default_profile():
    return {
        "mode": 3,
        "gdes_w": 0,
        "blo_w": 100,
        "bup_w": 400,
        "timeout_s": 0,
        "timeout_action": 0,
    }


def test_configured_fixed_passive_reference_can_start_and_activate_explicitly(
        tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "explicit-reference")
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_after_start = len(gateway.write_attempts)
        original_path = tmp_path / "explicit-reference" / "state" / (
            "original-snapshot.json")
        original_bytes = original_path.read_bytes()

        desired = _changed_profile()
        updated = controller.update_desired(desired)
        assert updated["desired"] == desired
        # Saving a pending reference never writes the inverter.
        assert len(gateway.write_attempts) == writes_after_start

        # Pending reference changes must not look like an external operator
        # change and must not stop autonomous supervision.
        status = controller.execution.supervise()
        assert status["state"] == "active_regulation", status
        assert status["active_regulation"] is True
        assert status["regulation_confirmed"] is True
        assert status["active_profile"] == {
            "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
            "timeout_s": 0, "timeout_action": 0}
        assert status["pending_reference_change"] is True
        assert len(gateway.write_attempts) == writes_after_start
        assert original_path.read_bytes() == original_bytes

        # Explicit activation applies the pending reference through the same
        # preflight/readback/budget path and preserves the obligation.
        activated = controller.execution_action("activate-reference", {"expected_desired": desired})
        assert activated["request_status"] == "success", activated
        assert gateway.write_attempts[-1] == (
            0x1187, encode_schedule(desired))
        assert len(gateway.write_attempts) == writes_after_start + 1
        active = controller.execution_status()
        assert active["state"] == "active_regulation"
        assert active["active_profile"] == desired
        assert active["pending_reference_change"] is False
        assert active["write_count_boot"] == 3
        assert active["restoration_required"] is True
        assert original_path.read_bytes() == original_bytes

        # Repeating explicit activation is a zero-write no-change operation.
        repeated = controller.execution_action("activate-reference", {"expected_desired": desired})
        assert repeated["request_status"] == "success", repeated
        assert repeated.get("no_change") is True
        assert len(gateway.write_attempts) == writes_after_start + 1
    finally:
        controller.close()


def test_changed_fixed_passive_reference_can_be_activated_from_monitoring(
        tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "changed-start")
    desired = _changed_profile()
    try:
        controller.update_desired(desired)
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.mode() == 3
        assert gateway.schedule() == {
            "gdes_w": -50, "blo_w": 150, "bup_w": 350}
        status = controller.execution_status()
        assert status["state"] == "active_regulation"
        assert status["active_profile"] == desired
        assert status["pending_reference_change"] is False
    finally:
        controller.close()


def test_persisted_changed_reference_reloads_after_restart_and_can_activate(
        tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "restart-changed")
    desired = _changed_profile()
    try:
        assert controller.start_ems()["request_status"] == "success"
        controller.update_desired(desired)
        writes_before_restart = len(gateway.write_attempts)
    finally:
        controller.close()

    from ari_sofar.ems_controller.config import load_controller_config
    from ari_sofar.ems_controller.controller import ShadowController
    from test_ems_controller import ReadOnlyFakeTransport

    restarted_config = load_controller_config(
        tmp_path / "restart-changed" / "controller.toml")
    # The generated config falls back to default desired on disk, while the
    # persisted desired.json overrides it as the pending stored reference.
    restarted = ShadowController(
        restarted_config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        recovered = restarted.execution.recover_on_start()
        assert recovered["state"] == "active_regulation", recovered
        # Restart recovery resumes the last activated profile and does not
        # silently apply the saved-but-pending changed reference.
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        status = restarted.execution_status()
        assert status["desired"] == desired
        assert status["state"] == "active_regulation"
        assert status["active_profile"]["blo_w"] == 100
        assert status["pending_reference_change"] is True
        assert len(gateway.write_attempts) == writes_before_restart
        activated = restarted.execution_action("activate-reference", {"expected_desired": desired})
        assert activated["request_status"] == "success", activated
        assert gateway.schedule() == {
            "gdes_w": -50, "blo_w": 150, "bup_w": 350}
    finally:
        restarted.close()


def test_exact_production_budget_blocks_reference_activation_without_writes(
        tmp_path, monkeypatch):
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "reserved-reference", monkeypatch)
    desired = _changed_profile()
    old_profile = {
        "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
        "timeout_s": 0, "timeout_action": 0,
    }
    try:
        h.controller.update_desired(desired)
        writes_before = len(h.gateway.write_attempts)
        monitored = h.controller.execution.supervise()
        assert monitored["state"] == "active_regulation", monitored
        assert monitored["active_profile"] == old_profile
        assert monitored["pending_reference_change"] is True
        assert monitored["write_count_boot"] == 7
        assert monitored["restoration_write_reserve"] == 1
        assert monitored["normal_write_headroom"] == 0
        assert len(h.gateway.write_attempts) == writes_before

        from ari_sofar.web.ems_controller import EmsControllerProxyError

        try:
            h.proxy.execution_action("activate-reference", {"expected_desired": desired})
        except EmsControllerProxyError as exc:
            assert "restoration reserve" in str(exc)
            assert "no write sent" in str(exc)
        else:
            raise AssertionError("reserved-budget activation must be refused")
        refused = h.controller.execution_action("activate-reference", {"expected_desired": desired})
        assert refused["request_status"] == "failure", refused
        assert refused["error_category"] == (
            "write_budget_reserved_for_restoration")
        assert refused["physical_transmission"] is False
        assert len(h.gateway.write_attempts) == writes_before
        status = h.controller.execution_status()
        assert status["state"] == "active_regulation"
        assert status["active_profile"] == old_profile
        assert status["pending_reference_change"] is True
        assert status["write_count_boot"] == 7
        assert status["max_writes_per_boot"] == 8
        assert status["restoration_write_reserve"] == 1
        assert status["normal_write_headroom"] == 0
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["unresolved_write"] is None
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        h.close()


def test_active_viewer_operator_status_reports_ems_manual_takeover_required(
        tmp_path, monkeypatch):
    h = _integrated(
        tmp_path, monkeypatch, manual_max_commands=3,
        ems_max_writes_per_boot=8, initial_mode=3,
        initial_schedule=(0, 100, 400))
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == (
            "success")
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                active = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                manual = active["manual_research"]
                guard = manual["ems_guard"]
                assert guard["blocked"] is True
                assert manual["operator_status"]["state"] == (
                    "manual_handover_required")
                assert "Manual Control" in manual["operator_status"]["detail"]
                assert manual["command_permission"]["apply"][
                    "blocker_code"] == "manual_handover_required"

                handover = h.proxy.execution_action("manual-control", {})
                assert handover["request_status"] == "success", handover
                h.sync()
                released = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                released_manual = released["manual_research"]
                assert released_manual["ems_guard"]["blocked"] is False
                assert released_manual["ems_guard"]["state"] == (
                    "manual_ownership")
                assert released_manual["operator_status"]["state"] in (
                    "locked", "authorized_inactive")

        asyncio.run(run())
    finally:
        h.close()


def test_activation_confirmation_contract_rejects_missing_or_outdated_values(
        tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "confirmation")
    desired = _changed_profile()
    try:
        assert controller.start_ems()["request_status"] == "success"
        controller.update_desired(desired)
        writes_before = len(gateway.write_attempts)
        for payload in (
                {},
                {"expected_desired": _default_profile()},
                {"expected_desired": {**desired, "blo_w": 999}}):
            result = controller.execution_action(
                "activate-reference", payload)
            assert result["request_status"] == "failure", result
            assert result["error_category"] == (
                "reference_confirmation_mismatch")
            assert result["physical_transmission"] is False
            assert len(gateway.write_attempts) == writes_before
        status = controller.execution_status()
        assert status["state"] == "active_regulation"
        assert status["active_profile"] == _default_profile()
        assert status["pending_reference_change"] is True

        activated = controller.execution_action(
            "activate-reference", {"expected_desired": dict(desired)})
        assert activated["request_status"] == "success", activated
        assert len(gateway.write_attempts) == writes_before + 1
        assert gateway.schedule() == {
            "gdes_w": -50, "blo_w": 150, "bup_w": 350}
    finally:
        controller.close()


def test_saved_zero_reference_while_active_keeps_reserve_and_stop_restore_slot(
        tmp_path, monkeypatch):
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "zero-draft-reserve", monkeypatch)
    zero_draft = {
        "mode": 3, "gdes_w": 0, "blo_w": 0, "bup_w": 0,
        "timeout_s": 0, "timeout_action": 0,
    }
    try:
        h.controller.update_desired(zero_draft)
        status = h.controller.execution.supervise()
        assert status["state"] == "active_regulation", status
        assert status["active_profile"] == _default_profile()
        assert status["pending_reference_change"] is True
        assert status["restoration_write_reserve"] == 1
        assert status["write_count_boot"] == 7
        assert status["normal_write_headroom"] == 0
        actions = status["actions"]
        assert actions["activate-reference"]["available"] is False
        assert actions["activate-reference"]["reason"] == (
            "write_budget_reserved_for_restoration")
        assert actions["stop-restore"]["available"] is True

        writes_before = len(h.gateway.write_attempts)
        stopped = h.proxy.execution_action("stop-restore", {})
        assert stopped["request_status"] == "success", stopped
        assert stopped.get("restored_verified") is True
        assert len(h.gateway.write_attempts) == writes_before + 1
        assert h.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        final = h.controller.execution_status()
        assert final["state"] == "monitoring"
        assert final["write_count_boot"] == 8
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        h.close()


def test_failed_start_after_stop_restore_at_budget_preserves_restored_state(
        tmp_path, monkeypatch):
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "failed-start-after-restore", monkeypatch)
    try:
        stopped = h.proxy.execution_action("stop-restore", {})
        assert stopped["request_status"] == "success", stopped
        assert stopped.get("restored_verified") is True
        restored = h.controller.execution_status()
        assert restored["state"] == "monitoring", restored
        assert restored["reason"] == "restored_and_stopped"
        assert restored["write_count_boot"] == 8
        assert restored["restoration_required"] is False
        assert restored["restoration_verified"] is True
        assert restored["active_profile"] is None
        assert restored["original_snapshot"]["digest"] == (
            json.loads(original_bytes)["capture_sha256"])
        assert snapshot_path.read_bytes() == original_bytes
        writes_before = len(h.gateway.write_attempts)

        started = h.controller.start_ems()
        assert started["request_status"] == "failure", started
        assert started["error_category"] == (
            "write_budget_reserved_for_restoration")
        assert started["physical_transmission"] is False
        assert len(h.gateway.write_attempts) == writes_before
        status = h.controller.execution_status()
        assert status["state"] == "monitoring", status
        assert status["reason"] == "restored_and_stopped"
        assert status["write_count_boot"] == 8
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert status["active_profile"] is None
        assert status["original_snapshot"]["digest"] == (
            json.loads(original_bytes)["capture_sha256"])
        assert snapshot_path.read_bytes() == original_bytes
        assert status["unresolved_write"] is None
        assert h.ownership.holder is None
        assert status["actions"]["start"]["available"] is False
        assert status["actions"]["start"]["reason"] == "preflight_blocked"
        assert "write_budget_reserved_for_restoration" in (
            status["actions"]["start"]["blockers"])
        assert "write_budget_reserved_for_restoration" in (
            status["start_readiness"]["blockers"])

        # Retrying cannot silently corrupt the restored state or overwrite the
        # original snapshot.
        again = h.controller.start_ems()
        assert again["request_status"] == "failure", again
        assert again["error_category"] == (
            "write_budget_reserved_for_restoration")
        assert len(h.gateway.write_attempts) == writes_before
        assert h.controller.execution_status()["state"] == "monitoring"
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        h.close()


def test_failed_transfer_after_stop_restore_at_budget_preserves_restored_state(
        tmp_path, monkeypatch):
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "failed-transfer-after-restore", monkeypatch)
    try:
        stopped = h.proxy.execution_action("stop-restore", {})
        assert stopped["request_status"] == "success", stopped
        restored = h.controller.execution_status()
        assert restored["state"] == "monitoring"
        assert restored["write_count_boot"] == 8
        assert restored["restoration_required"] is False
        assert restored["restoration_verified"] is True
        assert snapshot_path.read_bytes() == original_bytes
        writes_before = len(h.gateway.write_attempts)

        transferred = h.controller.transfer_and_activate_ems()
        assert transferred["request_status"] == "failure", transferred
        assert transferred["error_category"] == (
            "write_budget_reserved_for_restoration")
        assert transferred["physical_transmission"] is False
        assert len(h.gateway.write_attempts) == writes_before
        status = h.controller.execution_status()
        assert status["state"] == "monitoring", status
        assert status["reason"] == "restored_and_stopped"
        assert status["write_count_boot"] == 8
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert status["active_profile"] is None
        assert status["original_snapshot"]["digest"] == (
            json.loads(original_bytes)["capture_sha256"])
        assert snapshot_path.read_bytes() == original_bytes
        assert status["unresolved_write"] is None
        assert h.ownership.holder is None
    finally:
        h.close()


def _sanitized_legacy_production_fixture(
        tmp_path, monkeypatch, *, pending=None, include_last_verified=True):
    """Restart from a sanitized old-production state structure.

    The fixture keeps the production-shaped checksummed v2 execution state
    with 7/8 writes, restart_recovery_writes=6, reserve 1, original snapshot
    and ownership cleared on restart, but omits the additive active_profile
    field that the deployed 65374f8 controller did not persist.
    """
    from ari_sofar.ems_controller import execution as execution_module
    from ari_sofar.ems_controller.controller import ShadowController
    from test_ems_controller import ReadOnlyFakeTransport

    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "legacy-production", monkeypatch)
    if pending is not None:
        h.controller.update_desired(pending)
    original_digest = h.controller.execution_status()[
        "original_snapshot"]["digest"]
    writes_before = len(h.gateway.write_attempts)
    h.close()
    state_path = Path(h.controller.config.state_dir) / "execution.json"
    data = json.loads(state_path.read_text())
    assert data["schema"] == execution_module.EXECUTION_SCHEMA_V2
    data.pop("active_profile", None)
    data["state"] = "active_regulation"
    data["reason"] = "active_fixed_passive_verified_unchanged"
    data["ownership_held"] = False
    data["gateway_ownership"] = None
    if not include_last_verified:
        data["last_verified_actual"] = None
        data["last_verified_at"] = None
        data["last_verified_operating_state"] = None
    data["state_checksum"] = execution_module._state_checksum(data)
    state_path.write_text(json.dumps(data))
    restarted = ShadowController(
        h.controller.config, transport=ReadOnlyFakeTransport(),
        execution_reader=h.gateway, execution_writer=h.gateway,
        execution_ownership=h.ownership,
        clock=h.controller_clock.monotonic,
        wall_clock=h.controller_clock.wall)
    return NS(
        controller=restarted, gateway=h.gateway, ownership=h.ownership,
        snapshot_path=snapshot_path, original_bytes=original_bytes,
        original_digest=original_digest, writes_before=writes_before)


def test_sanitized_legacy_production_state_migrates_without_pending_activation(
        tmp_path, monkeypatch):
    fixture = _sanitized_legacy_production_fixture(
        tmp_path, monkeypatch, pending=_changed_profile())
    controller = fixture.controller
    try:
        recovered = controller.execution.recover_on_start()
        assert recovered["state"] == "active_regulation", recovered
        assert len(fixture.gateway.write_attempts) == fixture.writes_before
        assert fixture.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        status = controller.execution_status()
        assert status["active_profile"] == _default_profile()
        assert status["desired"] == _changed_profile()
        assert status["pending_reference_change"] is True
        assert status["write_count_boot"] == 7
        assert status["max_writes_per_boot"] == 8
        assert status["restart_recovery_writes"] == 6
        assert status["restoration_write_reserve"] == 1
        assert status["normal_write_headroom"] == 0
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["unresolved_write"] is None
        assert status["original_snapshot"]["digest"] == fixture.original_digest
        assert fixture.snapshot_path.read_bytes() == fixture.original_bytes
    finally:
        controller.close()


def test_recovery_without_active_or_last_verified_evidence_refuses_pending_reference(
        tmp_path, monkeypatch):
    fixture = _sanitized_legacy_production_fixture(
        tmp_path, monkeypatch, pending=_changed_profile(),
        include_last_verified=False)
    controller = fixture.controller
    try:
        recovered = controller.execution.recover_on_start()
        assert recovered["state"] == "fault", recovered
        assert recovered["reason"] == "active_profile_unavailable"
        assert recovered["restoration_required"] is True
        assert recovered["unresolved_write"] is None
        assert len(fixture.gateway.write_attempts) == fixture.writes_before
        assert fixture.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert fixture.snapshot_path.read_bytes() == fixture.original_bytes

        started = controller.start_ems()
        assert started["request_status"] == "failure", started
        # Deliberate operator Start now targets the stored desired reference,
        # but in this production-shaped 7/8 + reserve 1 state it must still
        # refuse without consuming the restoration reserve or writing.
        assert started["error_category"] == (
            "write_budget_reserved_for_restoration")
        assert len(fixture.gateway.write_attempts) == fixture.writes_before

        stopped = controller.stop_and_restore_ems()
        assert stopped["request_status"] == "success", stopped
        assert stopped.get("restored_verified") is True
        assert len(fixture.gateway.write_attempts) == fixture.writes_before + 1
        assert fixture.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        final = controller.execution_status()
        assert final["state"] == "monitoring"
        assert final["write_count_boot"] == 8
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert fixture.snapshot_path.read_bytes() == fixture.original_bytes
    finally:
        controller.close()


def test_manual_return_after_stop_restore_uses_stored_reference_not_manual(
        tmp_path):
    """After Stop & Restore clears active_profile, a Manual handover must not
    resurrect last_verified_actual as the active target. Start must apply the
    stored desired reference and capture the pre-start manual state as the new
    restoration original."""
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1110] = [3]
    gateway.set_schedule(-500, -150, 400)
    controller, gateway, _ownership, _clock = _controller(
        tmp_path / "manual-return-stored", gateway=gateway)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        stopped = controller.stop_and_restore_ems()
        assert stopped["request_status"] == "success", stopped
        restored = controller.execution_status()
        assert restored["state"] == STATE_MONITORING
        assert restored["active_profile"] is None
        assert restored["restoration_required"] is False
        assert gateway.mode() == 3
        assert gateway.schedule() == {
            "gdes_w": -500, "blo_w": -150, "bup_w": 400}

        handover = controller.manual_control_ems()
        assert handover["request_status"] == "success", handover
        handed_over = controller.execution_status()
        assert handed_over["state"] == STATE_MANUAL_OWNERSHIP
        assert handed_over["active_profile"] is None
        assert handed_over["restoration_required"] is False
        assert handed_over["desired"] == _default_profile()
        assert gateway.schedule() == {
            "gdes_w": -500, "blo_w": -150, "bup_w": 400}
        writes_before = len(gateway.write_attempts)

        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert gateway.write_attempts[writes_before:] == [
            (0x1187, encode_schedule(_default_profile()))]
        final = controller.execution_status()
        assert final["state"] == STATE_ACTIVE
        assert final["active_profile"] == _default_profile()
        assert final["desired"] == _default_profile()
        assert final["restoration_required"] is True
        original = json.loads(
            (tmp_path / "manual-return-stored" / "state" /
             "original-snapshot.json").read_text())["original"]
        # No prior obligation was active after Stop & Restore; the fresh
        # original is the current manual state immediately before Start.
        assert original["mode"] == 3
        assert original["gdes_w"] == -500
        assert original["blo_w"] == -150
        assert original["bup_w"] == 400
    finally:
        controller.close()


def test_manual_return_from_differing_manual_settings_preserves_obligation(
        tmp_path):
    """Returning from Manual resumes the stored active reference, writes only
    the differing schedule, and preserves the existing original obligation."""
    controller, gateway, ownership, _clock = _controller(
        tmp_path / "manual-return-preserve")
    try:
        assert controller.start_ems()["request_status"] == "success"
        snapshot_path = tmp_path / "manual-return-preserve" / "state" / (
            "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        handover = controller.manual_control_ems()
        assert handover["request_status"] == "success", handover
        # Simulate manual edits after takeover: current manual values differ
        # from the stored active EMS reference.
        gateway.set_schedule(-200, 50, 300)
        writes_before = len(gateway.write_attempts)

        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert gateway.write_attempts[writes_before:] == [
            (0x1187, encode_schedule(_default_profile()))]
        final = controller.execution_status()
        assert final["state"] == STATE_ACTIVE
        assert final["active_profile"] == _default_profile()
        assert final["restoration_required"] is True
        assert final["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
        assert ownership.holder is not None
    finally:
        controller.close()


def test_explicit_operator_start_targets_stored_desired_while_recovery_resumes_active(
        tmp_path):
    """Deliberate operator Start (Local or Manual) selects the stored desired
    reference; automatic restart/communication recovery resumes the previous
    verified active profile. Stored desired, previous active and manual
    profiles are all distinct, and original obligations are preserved."""
    previous_active = _default_profile()
    stored_desired = _changed_profile()
    manual_profile = {
        "mode": 3, "gdes_w": -500, "blo_w": -150, "bup_w": 400,
        "timeout_s": 0, "timeout_action": 0,
    }
    assert len({tuple(sorted(profile.items())) for profile in (
        previous_active, stored_desired, manual_profile)}) == 3

    # Explicit Local -> EMS selection: stored desired differs from manual.
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1110] = [3]
    gateway.set_schedule(-500, -150, 400)
    controller, gateway, _ownership, _clock = _controller(
        tmp_path / "explicit-local", gateway=gateway)
    try:
        controller.update_desired(stored_desired)
        writes_before = len(gateway.write_attempts)
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.schedule() == {
            "gdes_w": -50, "blo_w": 150, "bup_w": 350}
        assert gateway.write_attempts[writes_before:] == [
            (0x1187, encode_schedule(stored_desired))]
        final = controller.execution_status()
        assert final["active_profile"] == stored_desired
        assert final["desired"] == stored_desired
        assert final["pending_reference_change"] is False
        assert final["restoration_required"] is True
        original = json.loads(
            (tmp_path / "explicit-local" / "state" /
             "original-snapshot.json").read_text())["original"]
        assert (original["mode"], original["gdes_w"], original["blo_w"],
                original["bup_w"]) == (3, -500, -150, 400)
    finally:
        controller.close()

    # Explicit Manual -> EMS selection with a different previous active
    # profile and manual settings: Start activates stored desired, writes only
    # the schedule change and preserves the existing original obligation.
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1110] = [3]
    gateway.set_schedule(-500, -150, 400)
    controller, gateway, ownership, _clock = _controller(
        tmp_path / "explicit-manual", gateway=gateway)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        controller.update_desired(stored_desired)
        handover = controller.manual_control_ems()
        assert handover["request_status"] == "success", handover
        gateway.set_schedule(-500, -150, 400)
        snapshot_path = tmp_path / "explicit-manual" / "state" / (
            "original-snapshot.json")
        original_bytes = snapshot_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        writes_before = len(gateway.write_attempts)
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.schedule() == {
            "gdes_w": -50, "blo_w": 150, "bup_w": 350}
        assert gateway.write_attempts[writes_before:] == [
            (0x1187, encode_schedule(stored_desired))]
        final = controller.execution_status()
        assert final["state"] == STATE_ACTIVE
        assert final["active_profile"] == stored_desired
        assert final["desired"] == stored_desired
        assert final["pending_reference_change"] is False
        assert final["restoration_required"] is True
        assert final["original_snapshot"]["digest"] == original_digest
        assert snapshot_path.read_bytes() == original_bytes
        assert ownership.holder is not None
    finally:
        controller.close()

    # Automatic controller-restart recovery resumes the previous verified
    # active profile, never the pending stored desired or manual settings.
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x1110] = [3]
    gateway.set_schedule(-500, -150, 400)
    controller, gateway, ownership, clock = _controller(
        tmp_path / "auto-restart", gateway=gateway)
    restart_original_path = tmp_path / "auto-restart" / "state" / (
        "original-snapshot.json")
    try:
        assert controller.start_ems()["request_status"] == "success"
        controller.update_desired(stored_desired)
        restart_original_bytes = restart_original_path.read_bytes()
        restart_original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        config = controller.config
        controller.close()
        # Simulate manual settings present while the controller was down.
        gateway.set_schedule(-500, -150, 400)
        writes_before = len(gateway.write_attempts)
        from ari_sofar.ems_controller.controller import ShadowController
        from test_ems_controller import ReadOnlyFakeTransport
        restarted = ShadowController(
            config, transport=ReadOnlyFakeTransport(),
            execution_reader=gateway, execution_writer=gateway,
            execution_ownership=ownership, clock=clock.monotonic,
            wall_clock=clock.wall)
        try:
            recovered = restarted.execution.recover_on_start()
            assert recovered["state"] == STATE_ACTIVE, recovered
            assert gateway.schedule() == {
                "gdes_w": 0, "blo_w": 100, "bup_w": 400}
            assert gateway.write_attempts[writes_before:] == [
                (0x1187, encode_schedule(previous_active))]
            status = restarted.execution_status()
            assert status["active_profile"] == previous_active
            assert status["desired"] == stored_desired
            assert status["pending_reference_change"] is True
            assert status["restoration_required"] is True
            assert status["original_snapshot"]["digest"] == (
                restart_original_digest)
            assert restart_original_path.read_bytes() == restart_original_bytes
        finally:
            restarted.close()
    except Exception:
        try:
            controller.close()
        except Exception:
            pass
        raise

    # Automatic communication-interruption recovery also resumes the previous
    # verified active profile and leaves the stored desired pending.
    from test_ems_transient_resilience import _outage_controller
    name = "auto-comm"
    controller, gateway, ownership, clock = _outage_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    try:
        original_bytes = original_path.read_bytes()
        original_digest = controller.execution_status()[
            "original_snapshot"]["digest"]
        controller.update_desired(stored_desired)
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST, degraded
        ownership.unavailable = False
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE, recovered
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert len(gateway.write_attempts) == writes_before
        assert recovered["active_profile"] == previous_active
        assert recovered["desired"] == stored_desired
        assert recovered["pending_reference_change"] is True
        assert recovered["restoration_required"] is True
        assert recovered["original_snapshot"]["digest"] == original_digest
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_manual_return_with_pending_reference_preserves_reserve_without_writes(
        tmp_path, monkeypatch):
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "return-pending-reference", monkeypatch)
    desired = _changed_profile()
    try:
        h.controller.update_desired(desired)
        handover = h.proxy.execution_action("manual-control", {})
        assert handover["request_status"] == "success", handover
        h.sync()
        writes_before = len(h.gateway.write_attempts)

        from ari_sofar.web.ems_controller import EmsControllerProxyError
        with pytest.raises(EmsControllerProxyError) as exc_info:
            h.proxy.execution_action("start", {})
        assert "restoration reserve" in str(exc_info.value)
        assert "no write sent" in str(exc_info.value)
        assert len(h.gateway.write_attempts) == writes_before
        assert h.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        status = h.controller.execution_status()
        assert status["state"] == STATE_MANUAL_OWNERSHIP
        assert status["active_profile"] == _default_profile()
        assert status["desired"] == desired
        assert status["pending_reference_change"] is True
        assert status["write_count_boot"] == 7
        assert status["restoration_write_reserve"] == 1
        assert status["normal_write_headroom"] == 0
        assert snapshot_path.read_bytes() == original_bytes

        monitored = h.controller.execution.supervise()
        assert monitored["state"] == STATE_MANUAL_OWNERSHIP, monitored
        assert len(h.gateway.write_attempts) == writes_before
        assert monitored["active_profile"] == _default_profile()
        assert monitored["pending_reference_change"] is True
    finally:
        h.close()
