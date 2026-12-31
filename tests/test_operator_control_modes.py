"""Focused synthetic verification for three-mode control release correction."""
from __future__ import annotations

from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_MANUAL_OWNERSHIP, STATE_MONITORING,
)

from test_ems_autonomous_execution import _controller


def test_release_idle_manual_ownership_to_clean_local_is_non_physical(tmp_path):
    controller, gateway, ownership, _ = _controller(
        tmp_path / "three-mode-release")
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert controller.execution_status()["state"] == STATE_ACTIVE

        handover = controller.manual_control_ems()
        assert handover["request_status"] == "success", handover
        status = controller.execution_status()
        assert status["state"] == STATE_MANUAL_OWNERSHIP
        assert status["restoration_required"] is True
        assert status["actions"]["release-manual-ownership"]["available"] is False
        assert status["actions"]["release-manual-ownership"]["reason"] == (
            "restoration_obligation_active")
        writes_before = list(gateway.write_attempts)
        refused = controller.release_manual_ownership_ems()
        assert refused["request_status"] == "failure"
        assert refused["error_category"] == "restoration_obligation_active"
        assert gateway.write_attempts == writes_before
        assert controller.execution_status()["state"] == STATE_MANUAL_OWNERSHIP

        stopped = controller.stop_and_restore_ems()
        assert stopped["request_status"] == "success", stopped
        cleared = controller.execution_status()
        assert cleared["state"] == STATE_MONITORING
        assert cleared["restoration_required"] is False
        assert cleared["actions"]["release-manual-ownership"]["available"] is False
        assert cleared["actions"]["release-manual-ownership"]["reason"] == (
            "not_in_manual_ownership")

        second_handover = controller.manual_control_ems()
        assert second_handover["request_status"] == "success", second_handover
        idle = controller.execution_status()
        assert idle["state"] == STATE_MANUAL_OWNERSHIP
        assert idle["restoration_required"] is False
        assert idle["ownership"]["held"] is False
        assert idle["actions"]["release-manual-ownership"] == {
            "available": True, "reason": None}
        writes_before = list(gateway.write_attempts)
        released = controller.release_manual_ownership_ems()
        assert released["request_status"] == "success", released
        assert released["physical_transmission"] is False
        assert gateway.write_attempts == writes_before
        assert ownership.holder is None
        final = controller.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["reason"] == "manual_ownership_released_to_local"
        assert final["active_profile"] is None
        assert final["restoration_required"] is False
        assert final["restoration_failed"] is False
        assert final["ownership"]["held"] is False
        events = [event for event in controller.events(limit=100)["events"]
                  if event["event"] ==
                  "autonomous_manual_ownership_released_to_local"]
        assert events
        assert events[-1]["details"]["physical_transmission"] is False
    finally:
        controller.close()
