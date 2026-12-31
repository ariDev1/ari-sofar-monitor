"""Focused Viewer browser regressions for truthful control action availability.

Synthetic temporary database, loopback fixtures and fake EMS controller only;
no real gateway, inverter, production database or service is accessed.
"""
from __future__ import annotations

import pytest

from test_interactive_control_browser import (
    _open_control_details, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


def _open_lab_workspace(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(
        state="attached", timeout=20000)
    page.locator("#control-open").click()
    page.locator("#inverter-control-panel").wait_for(
        state="visible", timeout=10000)
    page.locator("#device-select").select_option(service["lab"].id)
    page.wait_for_function(
        """() => (document.getElementById('control-status-text')
            ?.textContent || '').includes('Labor synthetic')""",
        timeout=15000)
    page.wait_for_function(
        """() => !['Loading', 'Loading…'].includes(
            document.getElementById('control-status-badge')
            ?.textContent?.trim())""",
        timeout=15000)


def _historical_manual_status(route):
    response = route.fetch()
    payload = response.json()
    manual = payload.setdefault("manual_research", {})
    operator = manual.setdefault("operator_status", {})
    operator.update({
        "contract": "control_operator_status_v1",
        "state": "restoration_verified",
        "label": "Restoration successfully verified",
        "tone": "good",
    })
    route.fulfill(response=response, json=payload)


def test_labor_active_regulation_gates_return_and_unavailable_stop_restore(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    no_obligation = {"value": False}

    def mutate_ems(route):
        response = route.fetch()
        payload = response.json()
        for holder in (payload, payload.get("controller"),
                       payload.get("control")):
            if not isinstance(holder, dict):
                continue
            execution = holder.get("execution")
            if not isinstance(execution, dict) or not no_obligation["value"]:
                continue
            execution["restoration_required"] = False
            execution["restoration_verified"] = True
            actions = execution.setdefault("actions", {})
            actions["stop-restore"] = {
                "available": False,
                "reason": "restoration_not_available",
            }
            preview = {"available": False,
                       "reason": "restoration_not_required"}
            execution["restoration_preview"] = preview
            if "restoration_preview" in holder or holder is payload.get(
                    "control"):
                holder["restoration_preview"] = preview
        route.fulfill(response=response, json=payload)

    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.route("**/api/v1/ems/devices/inverter_lab/control*",
                       _historical_manual_status)
            page.route("**/api/v1/ems-controller/status*", mutate_ems)
            page.route("**/api/v1/ems-controller/control*", mutate_ems)
            try:
                _open_lab_workspace(page, service)
                page.wait_for_function(
                    """() => document.getElementById('unified-ownership')
                        ?.dataset.ownership === 'automatic'""",
                    timeout=15000)
                assert "Manual operation" not in page.locator(
                    "#unified-operation").inner_text()
                # No manual ownership/session: no enabled Return button.
                assert page.locator("#control-ems-return").count() == 0
                # Backend Start is already active; its disabled reason is clear.
                start = page.locator("#ems-start-ems")
                assert start.is_disabled()
                assert "already active" in (start.get_attribute("title") or "")
                # Applicable active-regulation controls remain enabled; the
                # non-primary Pause action stays available in advanced details.
                takeover = page.locator("#ems-manual-control-open")
                assert takeover.is_visible() and takeover.is_enabled()
                _open_control_details(page)
                pause = page.locator("#ems-pause-ems")
                assert pause.is_visible() and pause.is_enabled()

                # With no restoration obligation, no restoration action is
                # shown in the primary interface (no clickable no-op).
                no_obligation["value"] = True
                page.evaluate("""() => window.dispatchEvent(
                    new CustomEvent('ari:ems-controller-updated'))""")
                page.wait_for_function(
                    """() => !document.getElementById('ems-stop-restore')""",
                    timeout=15000)
                assert page.locator("#operator-restoration-choice").count() == 0
                assert page.locator("#control-ems-return").count() == 0
                assert not errors, errors
            finally:
                try:
                    page.unroute_all(behavior="ignoreErrors")
                except Exception:
                    pass
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_labor_manual_ownership_and_active_session_gate_actions(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    proxy.execution.state = "manual_ownership"
    proxy.execution.restoration_required = False
    service["runtime"].ems_controller_proxy = proxy
    session_mode = {"active": False}

    def mutate_manual(route):
        response = route.fetch()
        payload = response.json()
        manual = payload.setdefault("manual_research", {})
        if session_mode["active"]:
            payload["session"] = {
                "session_id": "synthetic-labor-session-0001",
                "operator": "synthetic-operator",
                "experiment_id": "synthetic-experiment",
            }
            payload["session_active"] = True
            manual["ems_guard"] = {
                "blocked": False, "state": "manual_ownership",
                "reason": None,
            }
            manual["operator_status"] = {
                "contract": "control_operator_status_v1",
                "state": "active_available",
                "label": "Manual session active", "tone": "good",
            }
            manual["authorization"] = {
                **(manual.get("authorization") or {}),
                "granted": True,
                "purpose": "inverter_characterization",
                "remaining_s": 600.0,
                "expires_at": "2026-12-30T00:00:00+00:00",
                "max_commands": 8,
                "commands_used": 0,
                "commands_remaining": 8,
                "commands_available_for_experiments": 4,
                "commands_reserved_for_restoration": 4,
            }
            manual["command_permission"] = {
                "apply": {
                    "blocked": False,
                    "reason": "Available subject to command preflight.",
                },
                "restore": {
                    "blocked": False,
                    "reason": "Available subject to restoration authorization "
                              "and readback preflight.",
                    "requires_renewal": False,
                },
                "effective_scopes": [],
            }
            manual["restoration"] = {
                **(manual.get("restoration") or {}),
                "required": False,
                "verified_original": True,
                "restore_available": True,
                "differences": {},
                "uncertain_writes": [],
            }
        route.fulfill(response=response, json=payload)

    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.route("**/api/v1/ems/devices/inverter_lab/control*",
                       mutate_manual)
            try:
                _open_lab_workspace(page, service)
                page.wait_for_function(
                    """() => document.getElementById('unified-ownership')
                        ?.dataset.ownership === 'manual'""",
                    timeout=15000)
                assert "no active session" in page.locator(
                    "#unified-ownership").inner_text().lower()
                return_button = page.locator("#control-ems-return")
                assert return_button.is_visible()
                assert return_button.is_enabled()
                assert page.locator("#operator-restoration-choice").count() == 0
                assert page.locator("#control-authority-local").is_enabled()

                # Active manual session: Return is disabled with a reason and
                # the single context-sensitive restoration action is the manual
                # Restore & finish action with its destination.
                session_mode["active"] = True
                _open_lab_workspace(page, service)
                page.wait_for_function(
                    """() => (document.getElementById('unified-ownership')
                        ?.textContent || '').includes(
                        'Manual ownership (session')""",
                    timeout=15000)
                return_button = page.locator("#control-ems-return")
                assert return_button.is_visible()
                assert return_button.is_disabled()
                assert "Restore & finish" in (
                    return_button.get_attribute("title") or "")
                assert page.locator("#ems-stop-restore").count() == 0
                restore_finish = page.locator("#control-restore-finish")
                assert restore_finish.is_visible()
                assert restore_finish.is_enabled()
                assert "Destination:" in page.locator(
                    "#control-restoration-destination").inner_text()
                assert not errors, errors
            finally:
                try:
                    page.unroute_all(behavior="ignoreErrors")
                except Exception:
                    pass
                page.close()
                browser.close()
    finally:
        service["stop"]()


class _OfflineEmsProxy(_FakeEmsProxy):
    def status_payload(self, *, events_limit=50):
        payload = super().status_payload(events_limit=events_limit)
        payload["online"] = False
        payload["service_status"] = "offline"
        payload["error"] = {
            "category": "timeout", "message": "synthetic controller offline",
        }
        payload["transient_timeout"] = False
        payload["persistent_timeout"] = False
        return payload

    def control_payload(self):
        payload = super().control_payload()
        payload["online"] = False
        payload["error"] = {
            "category": "timeout", "message": "synthetic controller offline",
        }
        payload["control"] = None
        return payload


def test_labor_controller_offline_hides_state_actions_with_reason(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    service["runtime"].ems_controller_proxy = _OfflineEmsProxy()
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_lab_workspace(page, service)
                page.wait_for_function(
                    """() => (document.getElementById(
                        'operator-action-message')?.textContent || '')
                        .includes('Controller offline')""",
                    timeout=15000)
                assert page.locator("#control-ems-return").count() == 0
                assert page.locator("#ems-stop-restore").count() == 0
                manual = page.locator("#ems-manual-control-open")
                assert manual.is_disabled()
                assert "unavailable" in (manual.get_attribute("title") or "").lower()
                assert "synthetic controller offline" in page.locator(
                    "#operator-action-message").inner_text()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
