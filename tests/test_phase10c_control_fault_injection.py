"""Phase 10C isolated control fault-injection regression tests.

Every gateway, inverter, acquisition owner, browser server and authorization
used here is synthetic and local. No real serial port, gateway, inverter,
production database/configuration or service is touched.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time
import urllib.request

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command.unbalanced_support import PhysicalCommandTransportError
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.ems_controller import execution as execution_module
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_ACTIVATING, STATE_FAULT, STATE_MANUAL_OWNERSHIP,
    STATE_MONITORING, STATE_PAUSED, STATE_RECOVERY_REQUIRED,
    STATE_RESTORING, STATE_STARTING, encode_schedule,
)
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.web.keys import RUNTIME
from test_control_lifecycle import (
    _phase2c_bound_manager_apply, _start_mode_apply,
)
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, FakeOwnership, _controller,
)
from test_ems_controller import ReadOnlyFakeTransport
from test_interactive_control_browser import (
    _apply_control, _authorize_ui, _open_control_details, _open_control_workspace,
    _select_mode, _start_control_service,
)
from test_ems_phase8_2a import _OwnedFakeGateway
from test_phase9b_lifecycle import (
    _integrated, _phase2c_bound_apply_post, _post,
)
from test_shared_acquisition import FakeClock, FakeReadTransport, _owner
from test_unbalanced_support_physical import (
    FakeSchedulePhysicalClient, _recovery_service,
    _refresh_telemetry_timestamps,
)


class _Crash(BaseException):
    """Abrupt process-termination stand-in escaping normal exception paths."""


class _ManualTakeoverGateway(_OwnedFakeGateway):
    """Autonomous gateway with an injectable command-lease release failure."""

    def __init__(self):
        super().__init__()
        self.fail_gateway_release = False

    def release_command_ownership(self, *, reason=None):
        if self.fail_gateway_release:
            raise execution_module.CommandOwnershipClientError(
                "synthetic gateway command ownership release failure",
                category="command_ownership_release_failed")
        return super().release_command_ownership(reason=reason)


def _control_url(service, device_id="inverter_home"):
    return (service["url"].rstrip("/") +
            f"/api/v1/ems/devices/{device_id}/control")


def _http_control_state(service, device_id="inverter_home"):
    with urllib.request.urlopen(_control_url(service, device_id), timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def _wait_control_state(service, predicate, *, timeout_s=8.0,
                        device_id="inverter_home"):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        try:
            last = _http_control_state(service, device_id)
        except Exception:
            last = None
        if last is not None and predicate(last):
            return last
        time.sleep(0.05)
    raise AssertionError(f"control state predicate not reached; last={last!r}")


def _blocking_fake_write(service):
    entered, release = threading.Event(), threading.Event()
    original = service["fake_client"].write_words

    def write_words(*args, **kwargs):
        entered.set()
        assert release.wait(15.0)
        return original(*args, **kwargs)

    service["fake_client"].write_words = write_words
    return entered, release


def _wait_event(event, page, *, timeout_s=8.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if event.is_set():
            return
        page.wait_for_timeout(25)
    raise AssertionError("expected server-side fault event was not reached")


# ---------------------------------------------------------------------------
# Browser fault injection: reload, closure and two-tab concurrency
# ---------------------------------------------------------------------------

def test_phase10c_browser_full_page_reload_during_command_execution(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1100, "height": 1000})
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            entered, release = _blocking_fake_write(service)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                _select_mode(page, "3")
                _apply_control(page)
                _wait_event(entered, page)

                # The browser request is in flight and the server is inside the
                # physical write. A full reload aborts only the browser request,
                # never the admitted server-side command.
                page.reload(wait_until="domcontentloaded")
                release.set()
                state = _wait_control_state(
                    service,
                    lambda item: (
                        (item.get("session") or {}).get(
                            "current_verified_values", {}).get(
                                "energy_storage_mode") == 3),
                    timeout_s=10.0)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert (state["manual_research"]["restoration"]["required"]
                        is True)

                # A fresh page session reconciles the already-admitted command
                # without transmitting a second write.
                _open_control_workspace(page, service)
                page.wait_for_function(
                    """() => /Session active/.test(
                        document.getElementById('control-status-badge')
                          ?.textContent || '')""",
                    timeout=10000)
                _open_control_details(page)
                assert "differs" in page.locator(
                    "#control-restoration-state").inner_text()
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_timeout(400)
                assert service["fake_client"].writes == [(0x1110, [3])]
                audit_path = service["production"].parent / (
                    "ari-sofar-control-audit.sqlite")
                store = ControlAuditStore(audit_path, read_only=True)
                try:
                    audit_id = state["session"]["audit_session_id"]
                    rows = store.physical_commands(audit_id)
                    assert len(rows) == 1
                    assert rows[0]["readback"]["value"] == 3
                finally:
                    store.close()
                assert not page_errors, page_errors
            finally:
                release.set()
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_phase10c_browser_closure_during_command_execution(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1100, "height": 1000})
            page = context.new_page()
            entered, release = _blocking_fake_write(service)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                _select_mode(page, "3")
                _apply_control(page)
                _wait_event(entered, page)
                # Closing the entire browser context during the admitted write
                # must not lose or duplicate the physical command.
                context.close()
                release.set()
            finally:
                release.set()

            state = _wait_control_state(
                service,
                lambda item: (
                    (item.get("session") or {}).get(
                        "current_verified_values", {}).get(
                            "energy_storage_mode") == 3),
                timeout_s=10.0)
            assert service["fake_client"].writes == [(0x1110, [3])]
            assert (state["manual_research"]["restoration"]["required"]
                    is True)
            deadline = time.monotonic() + 5.0
            while (time.monotonic() < deadline and
                   service["manager"].shutdown_status()
                   ["active_physical_dispatches"] != 0):
                time.sleep(0.02)
            assert (service["manager"].shutdown_status()
                    ["active_physical_dispatches"] == 0)

            # Reopening from a fresh browser context deterministically
            # reconciles the completed command with no duplicate write.
            context2 = browser.new_context(viewport={"width": 1100, "height": 1000})
            page2 = context2.new_page()
            try:
                _open_control_workspace(page2, service)
                page2.wait_for_function(
                    """() => /Session active/.test(
                        document.getElementById('control-status-badge')
                          ?.textContent || '')""",
                    timeout=10000)
                _open_control_details(page2)
                assert "differs" in page2.locator(
                    "#control-restoration-state").inner_text()
                assert service["fake_client"].writes == [(0x1110, [3])]
            finally:
                page2.close()
                context2.close()
                browser.close()
    finally:
        service["stop"]()


def test_phase10c_browser_simultaneous_two_tab_requests_single_write(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 1000})
            first = context.new_page()
            second = context.new_page()
            page_errors = []
            first_response = {"body": None}
            for page in (first, second):
                page.on("pageerror",
                        lambda error: page_errors.append(str(error)))
            def record_first_apply(response):
                if (response.request.method == "POST" and
                        response.url.endswith("/control/apply")):
                    try:
                        first_response["body"] = response.json()
                    except Exception as exc:
                        first_response["body"] = {"error": str(exc)}

            first.on("response", record_first_apply)
            entered, release = _blocking_fake_write(service)
            try:
                _open_control_workspace(first, service)
                _authorize_ui(first)
                _open_control_workspace(second, service)
                _select_mode(first, "3")

                _apply_control(first)
                _wait_event(entered, first)
                # Second tab submits its own operator request for the same
                # session/review while the first tab is still inside the
                # admitted physical command. Cross-tab progress disables the
                # button, so the request is sent from the second tab's fetch
                # context to force real server-side overlap.
                binding = second.evaluate("""async () => {
                  const state = await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control')).json();
                  const session = state.session || {};
                  const review = session.last_review || {};
                  window.__tabApplyPromise = fetch(
                    '/api/v1/ems/devices/inverter_home/control/apply', {
                      method: 'POST',
                      headers: {'Content-Type': 'application/json'},
                      body: JSON.stringify({
                        expected_device_id: state.device_id,
                        expected_review_id: review.review_id,
                        expected_session_id: session.session_id,
                        recovery_wait_s: 0,
                      }),
                    }).then(response => response.json());
                  return {review_id: review.review_id,
                          session_id: session.session_id};
                }""")
                assert binding["review_id"] and binding["session_id"]
                first.wait_for_timeout(150)
                assert service["fake_client"].writes == []
                release.set()

                deadline = time.monotonic() + 15.0
                while (time.monotonic() < deadline and
                       first_response["body"] is None):
                    first.wait_for_timeout(50)
                assert first_response["body"] is not None
                second_body = second.evaluate("() => window.__tabApplyPromise")
                assert first_response["body"]["request_status"] == "success"
                assert second_body["request_status"] == "failure"
                assert second_body["physical_transmission"] is False
                assert second_body["executed"] is False
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert len(service["fake_client"].writes) == 1
                state = _http_control_state(service)
                assert (state["session"]["current_verified_values"]
                        ["energy_storage_mode"] == 3)
                assert (state["manual_research"]["restoration"]["required"]
                        is True)
                with service["manager"]._lock:
                    execution = service["manager"]._sessions[
                        service["home"].id].get("physical_execution") or {}
                    assert execution.get("command_count") == 1
                assert (service["manager"].shutdown_status()
                        ["active_physical_dispatches"] == 0)
                audit_path = service["production"].parent / (
                    "ari-sofar-control-audit.sqlite")
                store = ControlAuditStore(audit_path, read_only=True)
                try:
                    rows = store.physical_commands(
                        state["session"]["audit_session_id"])
                    assert len(rows) == 1
                finally:
                    store.close()
                assert not page_errors, page_errors
            finally:
                release.set()
                first.close()
                second.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


# ---------------------------------------------------------------------------
# EMS manual takeover interruption before/after ownership release
# ---------------------------------------------------------------------------

def test_phase10c_manual_takeover_interrupted_before_ownership_release(tmp_path):
    gateway = _ManualTakeoverGateway()
    controller, gateway, ownership, _ = _controller(
        tmp_path / "takeover-before-release", gateway=gateway)
    original_path = tmp_path / "takeover-before-release" / "state" / (
        "original-snapshot.json")
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_bytes = original_path.read_bytes()
        writes_before = len(gateway.write_attempts)
        owner_id = controller.execution_status()["ownership"]["owner_id"]
        assert ownership.holder == owner_id
        assert gateway.gateway_lease["owner_id"] == owner_id

        # Fail before either lease is released: both owners remain unchanged
        # and no manual handover is claimed.
        gateway.fail_gateway_release = True
        failed = controller.manual_control_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "ownership_release_failed"
        assert failed["physical_transmission"] is False
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == "manual_handover_release_failed"
        assert status["ownership"]["held"] is True
        assert ownership.holder == owner_id
        assert ownership.mode == "autonomous_control"
        assert gateway.gateway_lease["owner_id"] == owner_id
        assert len(gateway.write_attempts) == writes_before
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert original_path.read_bytes() == original_bytes

        # Gateway lease release succeeds but local release fails: the local
        # owner stays sole holder and fail-closed state still never claims
        # handover completion.
        gateway.fail_gateway_release = False
        ownership.fail_release = True
        failed_local = controller.manual_control_ems()
        assert failed_local["request_status"] == "failure"
        assert failed_local["error_category"] == "ownership_release_failed"
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == "manual_handover_release_failed"
        assert status["ownership"]["held"] is True
        assert ownership.holder == owner_id
        assert gateway.gateway_lease is None
        assert len(gateway.write_attempts) == writes_before

        # Explicit retry after the release failure deterministically completes
        # the handover with no conflicting owner and no physical command.
        ownership.fail_release = False
        retried = controller.manual_control_ems()
        assert retried["request_status"] == "success", retried
        assert retried["manual_handover_ready"] is True
        assert retried["physical_transmission"] is False
        status = controller.execution_status()
        assert status["state"] == STATE_MANUAL_OWNERSHIP
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert gateway.gateway_lease is None
        assert len(gateway.write_attempts) == writes_before
        assert status["restoration_required"] is True
        assert original_path.read_bytes() == original_bytes
    finally:
        gateway.fail_gateway_release = False
        ownership.fail_release = False
        ownership.holder = None
        controller.close()


def test_phase10c_manual_takeover_interrupted_after_ownership_release(tmp_path):
    gateway = _ManualTakeoverGateway()
    controller, gateway, ownership, clock = _controller(
        tmp_path / "takeover-after-release", gateway=gateway)
    original_path = tmp_path / "takeover-after-release" / "state" / (
        "original-snapshot.json")
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_bytes = original_path.read_bytes()
        writes_before = len(gateway.write_attempts)
        assert gateway.gateway_lease is not None

        original_release = controller.execution._ownership_release

        def crash_after_release(reason, *, best_effort=False):
            released = original_release(reason, best_effort=best_effort)
            if released and reason == "manual_control_handover":
                raise _Crash("process killed after ownership release")
            return released

        controller.execution._ownership_release = crash_after_release
        try:
            with pytest.raises(_Crash):
                controller.manual_control_ems()
        finally:
            controller.execution._ownership_release = original_release
        # Both leases were actually released, even though durable state had
        # not yet recorded manual ownership.
        assert ownership.holder is None
        assert gateway.gateway_lease is None
        config = controller.config
    finally:
        controller.close()

    restarted = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(), clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        status = restarted.execution_status()
        assert status["state"] == STATE_MANUAL_OWNERSHIP, status
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert status["ownership"]["gateway_lease"] is None
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert original_path.read_bytes() == original_bytes
        assert gateway.gateway_lease is None
        assert len(gateway.write_attempts) == writes_before

        # A restart must not interpret the stale pre-handover durable state as
        # permission to reactivate automatic regulation or transmit writes.
        assert restarted.execution.recover_on_start()["state"] == \
            STATE_MANUAL_OWNERSHIP
        assert restarted.execution.supervise()["state"] == \
            STATE_MANUAL_OWNERSHIP
        assert gateway.gateway_lease is None
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
    finally:
        restarted.close()


# ---------------------------------------------------------------------------
# Return to automatic regulation interrupted during preflight / execution
# ---------------------------------------------------------------------------

def test_phase10c_return_to_automatic_interrupted_during_preflight(tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "return-preflight")
    original_path = tmp_path / "return-preflight" / "state" / (
        "original-snapshot.json")
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert controller.manual_control_ems()["request_status"] == "success"
        original_bytes = original_path.read_bytes()
        writes_before = len(gateway.write_attempts)

        def crash_in_preflight(*args, **kwargs):
            raise _Crash("process killed during return preflight")

        original_preflight = controller.execution._preflight
        controller.execution._preflight = crash_in_preflight
        try:
            with pytest.raises(_Crash):
                controller.start_ems()
        finally:
            controller.execution._preflight = original_preflight
        # Start state was durably persisted before preflight ran.
        persisted = json.loads(
            (Path(controller.config.state_dir) / "execution.json").read_text())
        assert persisted["state"] == STATE_STARTING
        assert len(gateway.write_attempts) == writes_before
        config = controller.config
    finally:
        controller.close()

    restarted = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(), clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        status = restarted.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["reason"] == "controller_restarted_during_start"
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert status["restoration_required"] is True
        assert original_path.read_bytes() == original_bytes
        assert len(gateway.write_attempts) == writes_before

        # No implicit retry/reacquisition/reactivation on startup or tick.
        assert restarted.execution.recover_on_start()["state"] == \
            STATE_RECOVERY_REQUIRED
        assert restarted.execution.supervise()["state"] == \
            STATE_RECOVERY_REQUIRED
        assert restarted.start_ems()["request_status"] == "failure"
        assert restarted.manual_control_ems()["request_status"] == "failure"
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes

        need_confirm = restarted.reconcile_ems({})
        assert need_confirm["request_status"] == "failure"
        assert need_confirm["error_category"] == \
            "reconciliation_confirmation_required"
        reconciled = restarted.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success", reconciled
        assert reconciled["physical_transmission"] is False
        assert restarted.execution_status()["state"] == STATE_PAUSED
        assert len(gateway.write_attempts) == writes_before

        returned = restarted.start_ems()
        assert returned["request_status"] == "success", returned
        assert returned.get("no_change") is True
        assert returned.get("physical_transmission") is False
        final = restarted.execution_status()
        assert final["state"] == STATE_ACTIVE
        assert final["active_regulation"] is True
        assert final["ownership"]["held"] is True
        assert final["restoration_required"] is True
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
    finally:
        restarted.close()


class _CrashAfterWriteGateway(FakeAutonomousGateway):
    def __init__(self):
        super().__init__()
        self.crash_after_next_write = False

    def write_words(self, register_address, words, *, request_id=None,
                    nonce=None):
        if self.crash_after_next_write:
            self.crash_after_next_write = False
            words = list(words)
            self.write_attempts.append((register_address, words))
            self.blocks[register_address] = list(words)
            self.writes.append((register_address, list(words)))
            raise _Crash("process killed during automatic return execution")
        return super().write_words(
            register_address, words, request_id=request_id, nonce=nonce)


def test_phase10c_return_to_automatic_interrupted_during_execution(tmp_path):
    gateway = _CrashAfterWriteGateway()
    controller, gateway, ownership, clock = _controller(
        tmp_path / "return-execution", gateway=gateway)
    original_path = tmp_path / "return-execution" / "state" / (
        "original-snapshot.json")
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert controller.manual_control_ems()["request_status"] == "success"
        original_bytes = original_path.read_bytes()
        writes_before = len(gateway.write_attempts)
        assert writes_before == 2

        # Settings differ from the stored active profile when the operator
        # returns to automatic regulation.
        gateway.set_schedule(0, 0, 0)
        gateway.crash_after_next_write = True
        with pytest.raises(_Crash):
            controller.start_ems()
        assert len(gateway.write_attempts) == 3
        assert gateway.writes[-1] == (
            0x1187, encode_schedule({"gdes_w": 0, "blo_w": 100,
                                     "bup_w": 400}))
        persisted = json.loads(
            (Path(controller.config.state_dir) / "execution.json").read_text())
        assert persisted["state"] == STATE_ACTIVATING
        assert persisted["inflight_write"] is not None
        config = controller.config
    finally:
        controller.close()

    restarted = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(), clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        status = restarted.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert status["restoration_required"] is True
        assert original_path.read_bytes() == original_bytes
        unresolved = status["unresolved_write"]
        assert unresolved is not None
        assert unresolved["register_address"] == 0x1187
        assert unresolved["expected_words"] == encode_schedule(
            {"gdes_w": 0, "blo_w": 100, "bup_w": 400})
        assert unresolved["no_automatic_retry"] is True
        assert unresolved["error_category"] == \
            "inflight_write_interrupted_on_restart"
        assert len(gateway.write_attempts) == 3

        # No automatic retry, replacement write or autonomous reactivation.
        assert restarted.execution.recover_on_start()["state"] == \
            STATE_RECOVERY_REQUIRED
        assert restarted.execution.supervise()["state"] == \
            STATE_RECOVERY_REQUIRED
        for blocked in (
                restarted.start_ems,
                restarted.transfer_and_activate_ems,
                restarted.manual_control_ems,
                restarted.stop_and_restore_ems):
            assert blocked()["request_status"] == "failure"
        assert len(gateway.write_attempts) == 3
        assert original_path.read_bytes() == original_bytes

        need_confirm = restarted.reconcile_ems({})
        assert need_confirm["request_status"] == "failure"
        assert need_confirm["error_category"] == \
            "reconciliation_confirmation_required"
        assert need_confirm["matched_expected"] is True
        assert len(gateway.write_attempts) == 3
        confirmed = restarted.reconcile_ems({"confirm": True})
        assert confirmed["request_status"] == "success", confirmed
        assert confirmed["physical_transmission"] is False
        assert confirmed["matched_expected"] is True
        after_reconcile = restarted.execution_status()
        assert after_reconcile["state"] == STATE_PAUSED
        assert after_reconcile["unresolved_write"] is None
        assert after_reconcile["restoration_required"] is True
        assert len(gateway.write_attempts) == 3

        returned = restarted.start_ems()
        assert returned["request_status"] == "success", returned
        assert returned.get("no_change") is True
        assert returned.get("physical_transmission") is False
        final = restarted.execution_status()
        assert final["state"] == STATE_ACTIVE
        assert final["active_regulation"] is True
        assert final["restoration_required"] is True
        assert len(gateway.write_attempts) == 3
        assert original_path.read_bytes() == original_bytes
    finally:
        restarted.close()


# ---------------------------------------------------------------------------
# Acquisition owner restart during an active manual command
# ---------------------------------------------------------------------------

def test_phase10c_acquisition_owner_restart_during_active_command(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path / "integrated", monkeypatch,
                    manual_max_commands=4)
    owner_dir = tmp_path / "local-owner"
    owner_dir.mkdir()
    clock = FakeClock(datetime.now(timezone.utc) - timedelta(seconds=1))
    transport1 = FakeReadTransport()
    owner1, _ = _owner(owner_dir, transport=transport1, clock=clock)
    holder = {"owner": owner1}
    owner2 = None
    try:
        assert owner1.run_cycle()["communication_outcome"] == "success"

        class LocalOwnerClient:
            def acquire_ownership(self, mode, owner_id, *, ttl_s, reason,
                                  wait_timeout_s=3.0):
                return holder["owner"].acquire_control_ownership(
                    mode, owner_id, ttl_s=ttl_s, reason=reason,
                    wait_timeout_s=wait_timeout_s)

            def release_ownership(self, owner_id, mode=None):
                return holder["owner"].release_control_ownership(
                    owner_id, mode)

            def close(self):
                return None

        h.manager._local_ownership_client = lambda _device: LocalOwnerClient()
        assert h.proxy.execution_action("start", {})[
            "request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()
        snapshot_path = h.ems_dir / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()

        entered, release = threading.Event(), threading.Event()
        original_write = h.gateway.write_words

        def blocking_write(*args, **kwargs):
            entered.set()
            assert release.wait(15.0)
            return original_write(*args, **kwargs)

        h.gateway.write_words = blocking_write

        async def run():
            nonlocal owner2
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op",
                     "experiment_id": "acquisition-owner-restart",
                     "max_commands": 4})
                assert started["request_status"] == "success", started
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                reviewed = await _post(client, h.device.id, "review", {})
                assert reviewed["review"]["executable"] is True, reviewed
                apply_task = asyncio.create_task(
                    _phase2c_bound_apply_post(
                        client, h.device.id, {"recovery_wait_s": 0}))
                assert await asyncio.to_thread(entered.wait, 5.0)

                lease = owner1.ownership.current()
                assert lease is not None
                assert lease["mode"] == "manual_control"
                assert lease["owner_id"].startswith("viewer-manual-control:")

                # Restart the synthetic local acquisition owner while the
                # command is inside its physical dispatch window.
                owner1.close()
                owner2 = LocalAcquisitionOwner(
                    owner1.config, transport=FakeReadTransport(),
                    clock=clock.monotonic, wall_clock=clock.wall)
                holder["owner"] = owner2
                restarted_lease = owner2.ownership.current()
                assert restarted_lease is not None
                assert restarted_lease["mode"] == "manual_control"
                assert restarted_lease["owner_id"] == lease["owner_id"]
                clock.advance(1.0)
                paused = owner2.run_cycle()
                assert paused["paused_for_ownership"] is True
                assert owner2.transport.calls == []
                refused = owner2.request_read(0x0404, 1, timeout_s=0.1)
                assert refused["request_status"] == "failure"
                assert refused["error_category"] == "ownership_paused"
                assert owner2.ownership.current()["mode"] == "manual_control"
                release.set()

                applied = await asyncio.wait_for(apply_task, 15.0)
                body = await applied.json()
                assert body["request_status"] == "success", body
                assert body["result_classification"] == "verified_readback"
                assert h.gateway.writes[-1] == (
                    0x1187, encode_schedule(
                        {"gdes_w": 0, "blo_w": 197, "bup_w": 400}))
                assert len(h.gateway.writes) == 3
                assert owner2.ownership.current() is None
                clock.advance(1.0)
                resumed = owner2.run_cycle()
                assert resumed["paused_for_ownership"] is False
                assert resumed["ownership"]["lease"]["mode"] == \
                    "local_acquisition"
                assert len(owner2.transport.calls) > 0
                assert snapshot_path.read_bytes() == original_bytes
                assert (h.controller.execution_status()["state"] ==
                        STATE_MANUAL_OWNERSHIP)
        try:
            asyncio.run(run())
        finally:
            release.set()
            h.gateway.write_words = original_write
    finally:
        if owner2 is not None:
            owner2.close()
        owner1.close()
        h.close()


# ---------------------------------------------------------------------------
# Gateway restart between physical write and readback; lost acknowledgement
# ---------------------------------------------------------------------------

class _GatewayRestartClient(FakeSchedulePhysicalClient):
    """Simulate a gateway dying after the physical write but before readback."""

    def __init__(self):
        super().__init__()
        self.restart_after_next_write = False

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        if self.restart_after_next_write:
            self.restart_after_next_write = False
            words = list(words)
            self.registers[register_address] = list(words)
            self.writes.append((register_address, list(words)))
            raise PhysicalCommandTransportError(
                "synthetic gateway restarted between physical write and readback",
                category="gateway_restarted",
                physical_transmission=True, outcome_unknown=True,
                write_acknowledged=False)
        return super().write_words(
            words, register_address=register_address,
            register_width=register_width, nonce=nonce,
            request_id=request_id)


def test_phase10c_gateway_restart_between_write_and_readback(tmp_path):
    service = _recovery_service(tmp_path, max_commands=6,
                                max_session_duration_s=600)
    manager = service["manager"]
    home = service["home"]
    client = _GatewayRestartClient()
    manager.physical_client_factory = lambda _auth: client
    _start_mode_apply(service, home)
    client.restart_after_next_write = True

    failed = _phase2c_bound_manager_apply(
        manager, home.id, {"recovery_wait_s": 0})
    assert failed["request_status"] == "failure", failed
    assert failed["status"] == "PHYSICAL_WRITE_OUTCOME_UNKNOWN"
    assert failed["outcome_unknown"] is True
    assert failed["physical_transmission"] is True
    assert failed["no_automatic_retry"] is True
    assert client.registers[0x1110] == [3]
    assert client.writes == [(0x1110, [3])]
    state = manager.state(home.id)
    uncertain = state["manual_research"]["restoration"]["uncertain_writes"]
    assert len(uncertain) == 1
    assert uncertain[0]["register_address"] == 0x1110
    assert uncertain[0]["status"] == "PHYSICAL_WRITE_OUTCOME_UNKNOWN"
    refused_end = manager.end_session(home.id)
    assert refused_end["request_status"] == "failure"
    assert refused_end["status"] == "REFUSED_UNCERTAIN_PHYSICAL_WRITE"
    assert client.writes == [(0x1110, [3])]

    # Reconnected gateway exposes the physically applied value. Explicit
    # restoration reconciles read-only and restores the exact original value
    # with no retry of the uncertain apply write.
    _refresh_telemetry_timestamps(service["production"], home.id)
    restored = manager.restore(home.id, {"recovery_wait_s": 0})
    assert restored["request_status"] == "success", restored
    assert restored["restoration_verified"] is True
    assert restored["executed"] is True
    reconciliation = restored["uncertain_write_reconciliation"]
    assert reconciliation["reconciled"] is True
    assert len(reconciliation["entries"]) == 1
    assert reconciliation["entries"][0]["raw_words"] == [3]
    assert client.writes == [(0x1110, [3]), (0x1110, [0])]
    assert client.registers[0x1110] == [0]
    state = manager.state(home.id)
    assert state["manual_research"]["restoration"][
        "uncertain_writes"] == []
    assert state["session"]["current_verified_values"][
        "energy_storage_mode"] == 0
    audit_path = Path(service["production"]).parent / (
        "ari-sofar-control-audit.sqlite")
    store = ControlAuditStore(audit_path, read_only=True)
    try:
        audit_id = state["session"]["audit_session_id"]
        assert store.verify_physical_chain(audit_id) is True
    finally:
        store.close()


class _LostAckGateway(FakeAutonomousGateway):
    """Simulate acknowledgement loss after a successful physical write."""

    def __init__(self, *, lose_ack_on_attempt: int):
        super().__init__()
        self.lose_ack_on_attempt = lose_ack_on_attempt
        self.successful_lost_acks = []

    def write_words(self, register_address, words, *, request_id=None,
                    nonce=None):
        attempt = len(self.write_attempts) + 1
        if attempt == self.lose_ack_on_attempt:
            words = list(words)
            self.write_attempts.append((register_address, words))
            self.blocks[register_address] = list(words)
            self.writes.append((register_address, list(words)))
            self.successful_lost_acks.append((register_address, list(words)))
            return {
                "request_status": "failure",
                "error_category": "write_outcome_unknown",
                "error_message":
                    "synthetic acknowledgement lost after successful write",
                "physical_transmission": True,
                "outcome_unknown": True,
                "write_acknowledged": False,
                "request_id": request_id,
            }
        return super().write_words(
            register_address, words, request_id=request_id, nonce=nonce)


def test_phase10c_lost_acknowledgement_after_successful_write(tmp_path):
    gateway = _LostAckGateway(lose_ack_on_attempt=2)
    controller, gateway, ownership, _ = _controller(
        tmp_path / "lost-ack", gateway=gateway)
    original_path = tmp_path / "lost-ack" / "state" / (
        "original-snapshot.json")
    desired_schedule = encode_schedule(
        {"gdes_w": 0, "blo_w": 100, "bup_w": 400})
    try:
        started = controller.start_ems()
        assert started["request_status"] == "failure", started
        assert started["error_category"] == "write_outcome_unknown"
        assert gateway.successful_lost_acks == [(0x1187, desired_schedule)]
        assert gateway.mode() == 3
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert len(gateway.write_attempts) == 2
        assert ownership.holder is None
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert status["restoration_required"] is True
        original = json.loads(original_path.read_text())["original"]
        assert original["mode"] == 0
        assert (original["gdes_w"], original["blo_w"], original["bup_w"]) == (
            0, 0, 0)
        unresolved = status["unresolved_write"]
        assert unresolved is not None
        assert unresolved["register_address"] == 0x1187
        assert unresolved["expected_words"] == desired_schedule
        assert unresolved["error_category"] == "write_outcome_unknown"
        assert unresolved["transmission"]["outcome_unknown"] is True
        assert unresolved["transmission"]["physical_transmission"] is True
        assert unresolved["no_automatic_retry"] is True

        # No automatic retry from supervision, pause, stop/restore or another
        # start while the uncertain write is unreconciled.
        assert controller.execution.supervise()["state"] == \
            STATE_RECOVERY_REQUIRED
        assert controller.pause_ems()["request_status"] == "failure"
        assert controller.stop_and_restore_ems()["request_status"] == \
            "failure"
        assert controller.start_ems()["request_status"] == "failure"
        assert len(gateway.write_attempts) == 2

        need_confirm = controller.reconcile_ems({})
        assert need_confirm["request_status"] == "failure"
        assert need_confirm["error_category"] == \
            "reconciliation_confirmation_required"
        assert need_confirm["matched_expected"] is True
        assert len(gateway.write_attempts) == 2
        reconciled = controller.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success", reconciled
        assert reconciled["physical_transmission"] is False
        assert reconciled["matched_expected"] is True
        after_reconcile = controller.execution_status()
        assert after_reconcile["state"] == STATE_PAUSED
        assert after_reconcile["unresolved_write"] is None
        assert after_reconcile["restoration_required"] is True
        assert len(gateway.write_attempts) == 2

        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored["restored_verified"] is True
        restore_writes = gateway.write_attempts[2:]
        assert restore_writes == [
            (0x1187, encode_schedule(
                {"gdes_w": 0, "blo_w": 0, "bup_w": 0})),
            (0x1110, [0]),
        ]
        final = controller.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert final["active_regulation"] is False
        assert len(gateway.write_attempts) == 4
    finally:
        controller.close()


# ---------------------------------------------------------------------------
# Controller restart during restoration
# ---------------------------------------------------------------------------

class _CrashDuringRestoreGateway(FakeAutonomousGateway):
    """Crash the controller after the first restoration step is verified."""

    def __init__(self):
        super().__init__()
        self.crash_after_schedule_restore = False
        self.schedule_zero_reads = 0

    def read(self, address, count):
        if (self.crash_after_schedule_restore and address == 0x1187 and
                count == 6 and self.blocks[0x1187] == [0] * 6):
            self.schedule_zero_reads += 1
            if self.schedule_zero_reads >= 2:
                self.crash_after_schedule_restore = False
                raise _Crash("process killed during restoration")
        return super().read(address, count)


def test_phase10c_controller_restart_during_restoration(tmp_path):
    gateway = _CrashDuringRestoreGateway()
    controller, gateway, ownership, clock = _controller(
        tmp_path / "restart-restoration", gateway=gateway)
    original_path = tmp_path / "restart-restoration" / "state" / (
        "original-snapshot.json")
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_bytes = original_path.read_bytes()
        writes_before_restore = len(gateway.write_attempts) == 2
        assert writes_before_restore is True
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        gateway.schedule_zero_reads = 0
        gateway.crash_after_schedule_restore = True

        with pytest.raises(_Crash):
            controller.stop_and_restore_ems()
        # First restoration step was physically applied and verified; the
        # remaining mode restoration did not run.
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert gateway.mode() == 3
        assert len(gateway.write_attempts) == 3
        persisted = json.loads(
            (Path(controller.config.state_dir) / "execution.json").read_text())
        assert persisted["state"] == STATE_RESTORING
        config = controller.config
    finally:
        controller.close()

    restarted = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(), clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        status = restarted.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["reason"] == "controller_restarted_during_restoration"
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert status["restoration_failed"] is True
        assert status["restoration_failure"]["category"] == \
            "controller_restarted_during_restoration"
        assert status["restoration_failure"]["no_automatic_retry"] is True
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["unresolved_write"] is None
        assert original_path.read_bytes() == original_bytes
        assert len(gateway.write_attempts) == 3

        # Restart/startup, supervision and new activation never retry or
        # silently discard restoration.
        assert restarted.execution.recover_on_start()["state"] == \
            STATE_RECOVERY_REQUIRED
        assert restarted.execution.supervise()["state"] == \
            STATE_RECOVERY_REQUIRED
        for blocked in (restarted.start_ems,
                        restarted.transfer_and_activate_ems,
                        restarted.manual_control_ems,
                        restarted.pause_ems):
            assert blocked()["request_status"] == "failure"
        assert len(gateway.write_attempts) == 3

        # Explicit fresh-preflight Stop & Restore resumes from the observed
        # partial state and performs only the remaining exact write.
        restored = restarted.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored["restored_verified"] is True
        assert gateway.write_attempts[3:] == [(0x1110, [0])]
        assert len(gateway.write_attempts) == 4
        assert gateway.mode() == 0
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        final = restarted.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["restoration_failed"] is False
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert final["active_regulation"] is False
        assert original_path.read_bytes() == original_bytes
    finally:
        restarted.close()
