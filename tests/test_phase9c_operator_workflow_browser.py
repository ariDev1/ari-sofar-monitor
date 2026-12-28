"""Focused Phase 9C Inverter Control browser workflow regressions.

Synthetic Worker service with loopback fixtures only; no production service,
configuration, serial port, gateway or inverter is accessed.
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from test_interactive_control_browser import (
    _authorize_ui, _open_control_workspace, _select_mode,
    _start_control_service,
)


class _FakeEmsExecution:
    """Minimal Viewer-proxy/controller execution double for UI coordination."""

    def __init__(self):
        self.state = "active_regulation"
        self.ownership = {
            "held": True,
            "mode": "autonomous_control",
            "owner_id": "ems-autonomous:inverter_home:27",
        }
        self.active_profile = {
            "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
            "timeout_s": 0, "timeout_action": 0,
        }
        self.desired = dict(self.active_profile)
        self.calls = []

    def execution_payload(self):
        active = self.state == "active_regulation"
        return {
            "state": self.state,
            "active_regulation": active,
            "regulation_confirmed": active,
            "ownership": {
                **self.ownership,
                "held": active,
                "mode": "autonomous_control" if active else "autonomous_control",
            } if active else {
                "held": False, "mode": "autonomous_control",
                "owner_id": "ems-autonomous:inverter_home:27",
            },
            "write_count_boot": 7,
            "max_writes_per_boot": 8,
            "restart_recovery_writes": 6,
            "restoration_write_reserve": 1,
            "restoration_required": True,
            "restoration_verified": False,
            "unresolved_write": None,
            "restoration_failed": False,
            "state_persistence_failed": False,
            "execution_state_corrupt": False,
            "recovery_required": False,
            "desired": dict(self.desired),
            "active_profile": dict(self.active_profile),
            "pending_reference_change": self.desired != self.active_profile,
            "normal_write_headroom": 0,
            "status_publication": {
                "fresh": True,
                "execution_status_fresh": True,
                "stale": False,
                "evaluated_at": "2026-12-27T19:50:00+00:00",
                "age_s": 0.2,
                "max_age_s": 15.0,
            },
            "supervision": {
                "healthy": active, "fresh": True, "age_s": 0.2,
                "blockers": [],
            },
            "authorization": {"valid": True},
            "actions": {
                "manual-control": {
                    "available": active, "reason": None},
                "start": {
                    "available": not active,
                    "reason": None if not active else "already_active",
                },
                "activate-reference": {
                    "available": active and self.desired != self.active_profile,
                    "reason": None if active and
                    self.desired != self.active_profile else
                    ("no_pending_reference_change" if active else "not_active"),
                },
                "pause": {"available": active, "reason": None},
                "stop-restore": {"available": True, "reason": None},
                "reconcile": {"available": False,
                              "reason": "no_unresolved_write"},
                "transfer-activate": {
                    "available": not active, "reason": None},
            },
            "restoration_failure": None,
        }


class _FakeEmsProxy:
    def __init__(self):
        self.config = NS(enabled=True, status_token_file="synthetic",
                         config_token_file="synthetic")
        self.execution = _FakeEmsExecution()
        self.client = NS(request=self._client_request)

    def _client_request(self, method, path, token_file=None, payload=None):
        if method == "GET" and path == "/v1/execution":
            return self.execution.execution_payload()
        raise AssertionError(f"unexpected controller request {method} {path}")

    def execution_action(self, action, payload=None):
        self.execution.calls.append((action, dict(payload or {})))
        if action == "manual-control":
            self.execution.state = "manual_ownership"
            return {
                "request_status": "success",
                "message": "Manual ownership ready; autonomous writes stopped "
                           "and ownership released to Inverter Control",
                "manual_handover_ready": True,
                "physical_transmission": False,
            }
        if action == "start":
            self.execution.state = "active_regulation"
            return {
                "request_status": "success",
                "message": "EMS started; Fixed Passive profile active and verified",
                "physical_transmission": False,
            }
        if action == "activate-reference":
            self.execution.active_profile = dict(self.execution.desired)
            return {
                "request_status": "success",
                "message": "Stored reference activated; readback verified",
                "changed": True,
                "physical_transmission": False,
            }
        raise AssertionError(f"unexpected action {action}")

    def _differences(self):
        fields = (
            "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
            "timeout_action",
        )
        return [
            {"field": key, "actual": self.execution.active_profile.get(key),
             "desired": self.execution.desired.get(key)}
            for key in fields
            if self.execution.active_profile.get(key) !=
            self.execution.desired.get(key)
        ]

    def status_payload(self, *, events_limit=50):
        execution = self.execution.execution_payload()
        differences = self._differences()
        configuration_status = "differs" if differences else "matches"
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "enabled": True,
            "online": True,
            "service_status": "online",
            "status_publication": {
                "fresh": True, "evaluated_at": "2026-12-27T19:50:00+00:00",
                "age_s": 0.2, "max_age_s": 15.0, "stale": False,
            },
            "error": None,
            "events": [],
            "controller": {
                "overall_status": configuration_status,
                "status_publication": {
                    "fresh": True,
                    "evaluated_at": "2026-12-27T19:50:00+00:00",
                    "age_s": 0.2, "max_age_s": 15.0, "stale": False,
                },
                "configuration": {
                    "actual": dict(self.execution.active_profile),
                    "desired": dict(self.execution.desired),
                    "differences": differences,
                    "status": configuration_status,
                },
                "execution": execution,
                "acquisition": {
                    "source": "snapshot",
                    "snapshot": {
                        "ownership": {
                            "lease": {
                                "mode": "autonomous_control",
                                "owner_id": "ems-autonomous:inverter_home:27",
                            },
                            "local_acquisition_paused_for_manual": False,
                        },
                        "sequence": 1,
                    },
                },
                "evidence": {"battery": {}, "protection": {}},
                "blockers": [],
            },
        }

    def configuration_payload(self):
        differences = self._differences()
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "error": None,
            "configuration": {
                "desired": dict(self.execution.desired),
                "actual": dict(self.execution.active_profile),
                "differences": differences,
                "comparison_status": "differs" if differences else "matches",
                "editable_bounds": {
                    "gdes_w": {"min": -500, "max": 400, "unit": "W"},
                    "blo_w": {"min": -200, "max": 400, "unit": "W"},
                    "bup_w": {"min": 0, "max": 400, "unit": "W"},
                },
                "storage": {"source": "test"},
            },
        }

    def update_configuration(self, payload):
        self.execution.desired = dict(payload)
        configuration = self.configuration_payload()["configuration"]
        configuration["readback"] = {
            "verified": True,
            "read_back_at": "2026-12-27T19:50:00+00:00",
        }
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "updated": True,
            "configuration": configuration,
            "readback": configuration["readback"],
            "shadow_reference_only": True,
            "physical_write_capability": False,
        }


def test_inverter_control_accepts_typed_negative_passive_values(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page, max_commands="4", duration="20")
                _select_mode(page, "3")
                number = page.locator("#control-gdes-number")
                number.wait_for(state="visible", timeout=10000)
                assert number.is_enabled()
                number.click()
                number.press("Control+A")
                number.press_sequentially("-50", delay=40)
                page.wait_for_function(
                    "() => document.getElementById('control-gdes-number')"
                    "?.value === '-50'", timeout=5000)
                assert number.input_value() == "-50"
                assert "-50" in page.locator(
                    "#control-gdes-proposed").inner_text()
                assert "Gdes" in page.locator(
                    "#control-pending-summary").inner_text()
                assert "-50 W" in page.locator(
                    "#control-pending-summary").inner_text()
                assert page.locator("#control-apply-changes").is_enabled()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_inverter_control_explicit_ems_takeover_and_return_workflow(
        tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    fake_proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = fake_proxy
    from ari_sofar.control import interactive
    from ari_sofar.control.shared_frame import manual_guard as real_manual_guard

    def shared_guard(runtime, device):
        # Exercise the production shared-snapshot guard logic against the
        # loopback fake execution double without changing the physical
        # fixture transport used by the manual authorization path.
        return real_manual_guard(
            NS(ems_controller_proxy=runtime.ems_controller_proxy),
            NS(id=device.id, transport="shared_snapshot"))

    monkeypatch.setattr(interactive, "manual_guard", shared_guard)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('control-operator-bar')"
                    "?.dataset.operatorState === 'manual_handover_required'",
                    timeout=10000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "EMS takeover required")
                assert "Manual Control" in page.locator(
                    "#control-operator-state-detail").inner_text()
                workflow = page.locator("#control-ems-workflow")
                assert workflow.is_visible()
                takeover = page.locator("#control-ems-takeover")
                assert takeover.is_visible() and takeover.is_enabled()
                assert page.locator("#control-ems-return").is_hidden()
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-authorize-ack").check()
                assert page.locator("#control-authorize-start").is_disabled()
                page.locator("#control-authorize-ack").uncheck()
                page.locator("#control-auth-close").click()

                page.once("dialog", lambda dialog: dialog.accept())
                takeover.click()
                page.wait_for_function(
                    "() => document.getElementById('control-operator-bar')"
                    "?.dataset.operatorState === 'locked'", timeout=15000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Locked")
                assert fake_proxy.execution.state == "manual_ownership"
                assert fake_proxy.execution.calls[0][0] == "manual-control"
                assert page.locator("#control-ems-takeover").is_hidden()
                return_button = page.locator("#control-ems-return")
                assert return_button.is_visible() and return_button.is_enabled()

                _authorize_ui(page, max_commands="4", duration="20")
                page.wait_for_function(
                    "() => document.getElementById('control-operator-bar')"
                    "?.dataset.operatorState === 'active_available'",
                    timeout=15000)
                assert return_button.is_visible()
                assert return_button.is_disabled()
                assert "Restore & finish" in return_button.get_attribute("title")

                ended = service["manager"].end_session(
                    service["home"].id, {"revoke_authorization": True})
                assert ended["request_status"] == "success", ended
                page.wait_for_function(
                    "() => document.getElementById('control-session-state')"
                    "?.textContent?.includes('Inactive')", timeout=15000)
                page.wait_for_function(
                    "() => document.getElementById('control-ems-return')"
                    "?.disabled === false", timeout=10000)
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#control-ems-return").click()
                page.wait_for_function(
                    "() => document.getElementById('control-operator-bar')"
                    "?.dataset.operatorState === 'manual_handover_required'",
                    timeout=15000)
                assert fake_proxy.execution.state == "active_regulation"
                assert fake_proxy.execution.calls[-1][0] == "start"
                assert page.locator("#control-ems-takeover").is_visible()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


class _LegacyEmsProxy(_FakeEmsProxy):
    """Simulate the previous controller without the new confirmation contract."""

    def status_payload(self, *, events_limit=50):
        payload = super().status_payload(events_limit=events_limit)
        execution = payload["controller"]["execution"]
        for key in ("active_profile", "pending_reference_change",
                    "pending_reference_change_fields"):
            execution.pop(key, None)
        execution["actions"].pop("activate-reference", None)
        return payload


def test_ems_panel_with_legacy_controller_hides_new_activation_contract(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    legacy_proxy = _LegacyEmsProxy()
    service["runtime"].ems_controller_proxy = legacy_proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 960, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#ems-controller-open").click()
                page.locator("#ems-controller-panel").wait_for(
                    state="visible", timeout=10000)
                page.locator("#ems-controller-actions").wait_for(
                    state="visible", timeout=10000)
                assert page.locator("#ems-manual-control-open").is_visible()
                assert page.locator("#ems-activate-reference").count() == 0
                assert page.locator("#ems-reference-status").count() == 0
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_ems_panel_save_pending_reference_and_explicit_activation(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    fake_proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = fake_proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 960, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#ems-controller-open").click()
                page.locator("#ems-controller-panel").wait_for(
                    state="visible", timeout=10000)
                budget_text = page.locator("#ems-execution-budget").inner_text()
                assert "7/8" in budget_text
                assert "headroom 0" in budget_text
                assert "restore reserve 1" in budget_text
                assert "restoration obligation required" in budget_text
                assert "auth valid" in budget_text
                assert page.locator("#ems-activate-reference").count() == 0

                editor = page.locator(
                    "details[data-section='editor']")
                editor.locator("summary").click()
                page.locator("#ems-config-form input[name='blo_w']").fill("150")
                page.locator("#ems-config-form input[name='bup_w']").fill("350")
                page.locator(
                    "#ems-config-form button[type='submit']").click()
                page.wait_for_function(
                    "() => /Stored reference saved and verified/.test("
                    "document.getElementById('ems-controller-body')"
                    "?.textContent || '')", timeout=15000)
                pending = page.locator("#ems-reference-status")
                pending.wait_for(state="visible", timeout=10000)
                assert "Pending reference change" in pending.inner_text()
                activate = page.locator("#ems-activate-reference")
                activate.wait_for(state="visible", timeout=10000)
                assert activate.is_enabled()
                assert fake_proxy.execution.active_profile[
                    "blo_w"] == 100
                assert fake_proxy.execution.desired["blo_w"] == 150

                page.once("dialog", lambda dialog: dialog.accept())
                activate.click()
                page.wait_for_function(
                    "() => document.getElementById('ems-controller-body')"
                    "?.textContent?.includes('Active applied reference matches "
                    "the stored desired reference')", timeout=15000)
                assert fake_proxy.execution.calls[-1][0] == (
                    "activate-reference")
                assert fake_proxy.execution.calls[-1][1][
                    "expected_desired"]["blo_w"] == 150
                assert fake_proxy.execution.active_profile[
                    "blo_w"] == 150
                assert page.locator("#ems-activate-reference").count() == 0
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
