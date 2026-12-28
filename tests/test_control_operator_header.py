"""Focused synthetic coverage for the operator status and command bar.

All communication uses the existing fake serial command client and temporary
SQLite fixtures. No physical device, production configuration or service is
used.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading

import pytest

from test_interactive_control_browser import (
    _apply_control, _authorize_ui, _open_control_details, _open_control_workspace,
    _select_mode, _start_control_service,
)


def _operator_state(payload: dict) -> dict:
    return payload["manual_research"]["operator_status"]


def _manual(payload: dict) -> dict:
    return payload["manual_research"]


def test_backend_operator_budget_permission_and_states_are_authoritative(tmp_path):
    service = _start_control_service(tmp_path, with_template=True)
    manager = service["manager"]
    home = service["home"]
    try:
        locked = manager.state(home.id)
        manual = _manual(locked)
        assert _operator_state(locked)["state"] == "locked"
        assert manual["command_budget"]["available"] is False
        assert manual["command_permission"]["apply"]["blocked"] is True
        assert manual["command_permission"]["apply"]["blocker_code"] == (
            "authorization_required")
        assert manual["command_permission"]["restore"]["blocked"] is True
        assert manual["latest_command"]["available"] is False

        created = manager.create_physical_authorization(home.id, {
            "operator": "synthetic-operator",
            "experiment_id": "header-budget",
            "max_commands": 4,
            "max_session_duration_s": 1200,
            "operator_on_site": True,
            "independent_shutdown_ready": True,
            "explicit_write_authorization": True,
        })
        assert created["request_status"] == "success", created
        authorized = manager.state(home.id)
        manual = _manual(authorized)
        assert _operator_state(authorized)["state"] == "authorized_inactive"
        assert manual["command_permission"]["apply"]["blocked"] is True
        assert manual["command_permission"]["apply"]["blocker_code"] == (
            "session_inactive")
        assert manual["command_budget"] == {
            **manual["command_budget"],
            "available": True,
            "purpose": "experiment",
            "total_authorized": 4,
            "commands_consumed": 0,
            "commands_available_for_experiments": 4,
            "commands_reserved_for_restoration": 0,
            "restoration_commands_required": 0,
            "total_remaining_capacity": 4,
            "commands_remaining": 4,
            "restoration_only": False,
        }

        started = manager.request_session(home.id, {
            "operator": "synthetic-operator",
            "experiment_id": "header-budget",
        })
        assert started["request_status"] == "success", started
        active = manager.state(home.id)
        manual = _manual(active)
        assert _operator_state(active)["state"] == "active_available"
        assert manual["command_permission"]["apply"]["blocked"] is False
        assert manual["command_permission"]["restore"]["blocked"] is False
        assert manual["command_budget"]["commands_available_for_experiments"] == 4

        assert manager.propose(home.id, {
            "values": {"energy_storage_mode": 3}})["request_status"] == "success"
        assert manager.review(home.id, {})["request_status"] == "success"
        mode_applied = _phase2c_bound_manager_apply(manager, home.id, {})
        assert mode_applied["request_status"] == "success", mode_applied
        after_mode = manager.state(home.id)
        manual = _manual(after_mode)
        assert manual["command_budget"]["commands_consumed"] == 1
        assert manual["command_budget"]["restoration_commands_required"] == 1
        assert manual["command_budget"]["commands_reserved_for_restoration"] == 1
        assert manual["command_budget"]["commands_available_for_experiments"] == 2
        assert manual["command_budget"]["total_remaining_capacity"] == 3
        assert manual["latest_command"]["action"] == "apply"
        assert manual["latest_command"]["outcome"] == "verified"
        assert manual["latest_command"]["duration_s"] is not None

        assert manager.propose(home.id, {
            "values": {"gdes_w": 0, "blo_w": 0, "bup_w": 120}},
        )["request_status"] == "success"
        assert manager.review(home.id, {})["request_status"] == "success"
        schedule_applied = _phase2c_bound_manager_apply(manager, home.id, {})
        assert schedule_applied["request_status"] == "success", schedule_applied
        restoration_only = manager.state(home.id)
        manual = _manual(restoration_only)
        assert _operator_state(restoration_only)["state"] == "restoration_only"
        budget = manual["command_budget"]
        assert budget["total_authorized"] == 4
        assert budget["commands_consumed"] == 2
        assert budget["commands_available_for_experiments"] == 0
        assert budget["commands_reserved_for_restoration"] == 2
        assert budget["total_remaining_capacity"] == 2
        assert budget["restoration_only"] is True
        assert manual["command_permission"]["apply"]["blocked"] is True
        assert manual["command_permission"]["apply"]["blocker_code"] == (
            "restoration_command_budget_reserved")
        assert manual["command_permission"]["restore"]["blocked"] is False
        assert "0 experimental commands available" in _operator_state(
            restoration_only)["detail"]

        # The backend still refuses the experimental command before any write,
        # while the frontend permission payload already exposes the restriction.
        assert manager.propose(home.id, {
            "values": {"energy_storage_mode": 0}})["request_status"] == "success"
        assert manager.review(home.id, {})["request_status"] == "success"
        refused = _phase2c_bound_manager_apply(manager, home.id, {})
        assert refused["request_status"] == "failure"
        assert refused["status"] == "REFUSED_RESTORATION_BUDGET_RESERVED"
        assert refused["physical_transmission"] is False
        refused_state = manager.state(home.id)
        manual = _manual(refused_state)
        assert manual["latest_command"]["outcome"] == "refused"
        assert "restoration_command_budget_reserved" in manual[
            "latest_command"]["blocker_codes"]
        assert manual["restoration"]["required"] is True
        assert _operator_state(refused_state)["state"] == "restoration_only"

        restored = manager.restore(home.id, {"recovery_wait_s": 0})
        assert restored["request_status"] == "success", restored
        assert restored["restoration_verified"] is True
        verified = manager.state(home.id)
        manual = _manual(verified)
        assert manual["restoration"]["required"] is False
        assert manual["latest_command"]["action"] == "restore"
        assert manual["latest_command"]["outcome"] == "verified"
        assert manual["latest_command"]["duration_s"] is not None
        assert _operator_state(verified)["state"] == "restoration_verified"

        ended = manager.end_session(home.id, {"revoke_authorization": True})
        assert ended["request_status"] == "success", ended
        after_end = manager.state(home.id)
        manual = _manual(after_end)
        assert manual["session_active"] is False
        assert manual["latest_command"]["action"] == "restore"
        assert manual["latest_command"]["outcome"] == "verified"
        assert _operator_state(after_end)["state"] == "restoration_verified"
    finally:
        service["stop"]()


def test_browser_operator_bar_restoration_only_blocks_apply_but_not_restore(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _open_control_details(page)
                assert page.locator("#control-operator-bar").get_attribute(
                    "data-operator-state") == "locked"
                assert page.locator("#control-status-badge").text_content().strip() == "Locked"
                assert "Authorization required" in page.locator(
                    "#control-operator-state").inner_text()
                assert "Authorize to start" in page.locator(
                    "#control-operator-state-detail").inner_text()
                # No active session: permanent header fields remain visible
                # and show placeholders; Apply and Restore & finish are disabled.
                assert page.locator("#control-budget-state").is_visible()
                assert page.locator("#control-budget-state").inner_text().strip() == "—"
                assert page.locator("#control-restoration-reserve").is_visible()
                assert page.locator("#control-restoration-reserve").inner_text().strip() == "—"
                assert page.locator("#control-restore-finish").is_visible()
                assert page.locator("#control-restore-finish").is_disabled()
                assert page.locator("#control-apply-changes").is_disabled()
                # Details open a compact popover, formatted as fields rather
                # than raw backend JSON, without expanding the toolbar height.
                header_height = page.locator("#control-operator-bar").bounding_box()["height"]
                page.locator("#control-operator-details > summary").click()
                page.locator("#control-operator-popover").wait_for(
                    state="visible", timeout=5000)
                details = page.locator("#control-operator-technical").inner_text()
                low_details = details.lower()
                assert "operator state" in low_details and "locked" in low_details
                assert "permissions" in low_details and "apply" in low_details
                assert "blocked" in low_details
                assert "{" not in details and "[" not in details
                assert abs(page.locator(
                    "#control-operator-bar").bounding_box()["height"] - header_height) <= 1
                page.locator("#control-operator-details > summary").click()

                _authorize_ui(page, max_commands="4", duration="20")
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'active_available'""",
                    timeout=10000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Session active")
                assert "Available — preflight on Apply" in page.locator(
                    "#control-operator-state").inner_text()
                assert "Active ·" in page.locator("#control-session-state").inner_text()
                assert "remaining" in page.locator("#control-session-state").inner_text()
                assert page.locator("#control-budget-state").inner_text().strip() == (
                    "4 available")
                assert page.locator("#control-restoration-reserve").inner_text().strip() == "0"
                assert page.locator("#control-budget-state").is_visible()
                assert page.locator("#control-restoration-reserve").is_visible()
                assert "permission" in page.locator(
                    "#control-command-state").inner_text().lower()
                assert page.locator("#control-last-command-state").inner_text().strip() == (
                    "No command yet")
                page.locator("#control-operator-details > summary").click()
                details = page.locator("#control-operator-technical").inner_text()
                low_details = details.lower()
                assert "command budget" in low_details
                assert "total authorized" in low_details and "4 commands" in low_details
                assert "consumed" in low_details and "0 commands" in low_details
                assert "available for experiments" in low_details
                assert "reserved for restoration" in low_details
                assert "total remaining capacity" in low_details
                page.locator("#control-operator-details > summary").click()

                # Apply mode then schedule through the mocked gateway.
                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                page.wait_for_function("""() => /Applied · verified/.test(
                    document.getElementById('control-last-command-state')?.textContent || '')""",
                    timeout=10000)
                latest_detail = page.locator(
                    "#control-last-command-state-detail").inner_text()
                assert " s · " in latest_detail
                page.locator("#control-bup-number").fill("120")
                page.locator("#control-bup-number").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Bup 120 W applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'restoration_only'""",
                    timeout=10000)

                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Restoration only")
                assert "Restore & finish available" in page.locator(
                    "#control-operator-state").inner_text()
                assert page.locator("#control-budget-state").inner_text().strip() == (
                    "0 available")
                assert page.locator("#control-restoration-reserve").inner_text().strip() == "2"
                assert page.locator("#control-budget-state").is_visible()
                assert page.locator("#control-restoration-reserve").is_visible()
                assert page.locator("#control-restoration-state").get_attribute(
                    "data-actionable") == "true"
                # The Operating mode note occupies its own row and never overlaps
                # the verified value or description in the deployed Viewer.
                mode_boxes = page.evaluate("""() => {
                  const ids = ['control-mode-verified', 'control-mode-availability',
                    'control-mode-description'];
                  const rects = ids.map(id => {
                    const el = document.getElementById(id);
                    if (!el || el.hidden) return null;
                    const r = el.getBoundingClientRect();
                    return {id, left:r.left, right:r.right, top:r.top, bottom:r.bottom};
                  }).filter(Boolean);
                  const overlap = (a,b) => a.left < b.right - 0.5 &&
                    a.right > b.left + 0.5 && a.top < b.bottom - 0.5 &&
                    a.bottom > b.top + 0.5;
                  const overlaps = [];
                  for (let i = 0; i < rects.length; i++)
                    for (let j = i + 1; j < rects.length; j++)
                      if (overlap(rects[i], rects[j])) overlaps.push([rects[i].id, rects[j].id]);
                  return {overlaps,
                    note: document.getElementById('control-mode-availability')?.innerText || ''};
                }""")
                assert not mode_boxes["overlaps"], mode_boxes
                assert "restoration" in mode_boxes["note"].lower(), mode_boxes
                # Modes stay visible/reviewable; the unified Apply bar explains
                # the restoration-budget restriction without hiding controls.
                assert page.locator("#control-mode-segment-3").is_enabled()
                assert page.locator("#control-apply-changes").is_disabled()
                assert "restoration" in page.locator(
                    "#control-apply-reason").inner_text().lower()
                # Restoration remains available and never blocked by the
                # experimental budget restriction.
                assert page.locator("#control-restore-finish").is_enabled()

                page.locator("#control-operator-details > summary").click()
                technical = page.locator("#control-operator-technical").inner_text()
                assert "restoration_command_budget_reserved" in technical
                assert "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED" in technical
                assert "readback match" in technical.lower() and "yes" in technical.lower()
                assert "operating mode, Bup" in technical
                assert "{" not in technical and "[" not in technical
                page.locator("#control-operator-details > summary").click()

                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'restoration_verified'""",
                    timeout=10000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Restoration verified")
                assert "Restoration successfully verified" in page.locator(
                    "#control-operator-state").inner_text()
                assert page.locator("#control-last-command-state").inner_text().strip() == (
                    "Restored · verified")
                assert "Original restored" in page.locator(
                    "#control-restoration-state").inner_text()
                assert page.locator("#control-budget-state").is_visible()
                assert page.locator("#control-restoration-reserve").is_visible()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_browser_operator_executing_and_restoration_in_progress_states(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    manager = service["manager"]
    client = service["fake_client"]
    original_write = client.write_words
    entered_apply, release_apply = threading.Event(), threading.Event()
    entered_restore, release_restore = threading.Event(), threading.Event()
    restore_phase = {"active": False}

    def delayed_write(*args, **kwargs):
        if restore_phase["active"]:
            entered_restore.set()
            assert release_restore.wait(15)
        else:
            entered_apply.set()
            assert release_apply.wait(15)
        return original_write(*args, **kwargs)

    client.write_words = delayed_write
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 960, "height": 1000})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page, max_commands="6", duration="20")
                _open_control_details(page)
                _select_mode(page, "3")
                _apply_control(page)
                assert entered_apply.wait(10)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'command_executing'""",
                    timeout=10000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Command executing")
                assert "Command in progress" in page.locator(
                    "#control-operator-state").inner_text()
                release_apply.set()
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)

                restore_phase["active"] = True
                page.locator("#control-restore-finish").click()
                assert entered_restore.wait(10)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'restoration_in_progress'""",
                    timeout=10000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Restoration in progress")
                assert "Restoring original" in page.locator(
                    "#control-operator-state").inner_text()
                assert page.locator("#control-restore-finish").is_disabled()
                release_restore.set()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Restoration verified")
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        entered_apply.set()
        entered_restore.set()
        service["stop"]()


def test_browser_operator_failed_or_uncertain_outcome_blocks_new_apply(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    manager = service["manager"]
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 960, "height": 1000})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page, max_commands="6", duration="20")
                _open_control_details(page)
                # A definitive backend restriction (restoration time reserve)
                # disables experimental Apply controls while keeping restore.
                auth_data = json.loads(service["auth_path"].read_text())
                now = datetime.now(timezone.utc)
                near_expiry = dict(auth_data)
                near_expiry["issued_at"] = (now - timedelta(minutes=17)).isoformat()
                near_expiry["expires_at"] = (now + timedelta(seconds=45)).isoformat()
                service["auth_path"].write_text(json.dumps(near_expiry))
                service["auth_path"].chmod(0o600)
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'active_blocked'""",
                    timeout=15000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Command blocked")
                assert "Restoration time reserve" in page.locator(
                    "#control-operator-state").inner_text()
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-restore-finish").is_enabled()
                service["auth_path"].write_text(json.dumps(auth_data))
                service["auth_path"].chmod(0o600)
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'active_available'""",
                    timeout=15000)
                with manager._lock:
                    session = manager._sessions[service["home"].id]
                    session["last_apply"] = {
                        "request_status": "failure",
                        "status": "PHYSICAL_WRITE_OUTCOME_UNKNOWN",
                        "error_category": "communication_failure",
                        "outcome_unknown": True,
                        "physical_transmission": True,
                        "executed": True,
                        "requested_at": "2026-12-20T12:00:00+00:00",
                        "message": "synthetic uncertain write outcome",
                        "timing": {"total_s": 0.75},
                    }
                    session["uncertain_physical_writes"] = [{
                        "register_address": 0x1110,
                        "register_width": 1,
                        "status": "PHYSICAL_WRITE_OUTCOME_UNKNOWN",
                        "outcome_unknown": True,
                        "physical_transmission": True,
                        "recorded_at": "2026-12-20T12:00:00+00:00",
                    }]
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'failed_or_uncertain'""",
                    timeout=15000)
                assert page.locator("#control-status-badge").text_content().strip() == (
                    "Critical alert")
                assert "Failed or uncertain command outcome" in page.locator(
                    "#control-operator-state").inner_text()
                assert page.locator("#control-last-command-state").inner_text().strip() == (
                    "Uncertain · verify readback")
                assert "0.75 s" in page.locator(
                    "#control-last-command-state-detail").inner_text()
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-restore-finish").is_enabled()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def _assert_status_bar_geometry(page, width, theme):
    metrics = page.evaluate("""() => {
      const band = document.querySelector('#control-operator-bar');
      const panel = document.querySelector('#inverter-control-panel');
      const response = document.querySelector('#control-response-card');
      const visible = node => {
        const style = getComputedStyle(node);
        const rect = node.getBoundingClientRect();
        return style.display !== 'none' && style.visibility !== 'hidden' &&
          rect.width > 0 && rect.height > 0;
      };
      const rect = node => {
        const r = node.getBoundingClientRect();
        return {left: r.left, right: r.right, top: r.top, bottom: r.bottom,
          width: r.width, height: r.height};
      };
      const overlaps = (a, b) => a.left < b.right - 0.5 &&
        a.right > b.left + 0.5 && a.top < b.bottom - 0.5 &&
        a.bottom > b.top + 0.5;
      const groups = [
        ...band.querySelectorAll('.control-toolbar-row1 > *'),
        ...band.querySelectorAll('.control-toolbar-row2 > *'),
        ...band.querySelectorAll('.control-toolbar-row3 > *'),
      ].filter(visible);
      const overlapsFound = [];
      for (let i = 0; i < groups.length; i++) {
        for (let j = i + 1; j < groups.length; j++) {
          if (overlaps(rect(groups[i]), rect(groups[j]))) {
            overlapsFound.push([groups[i].className, groups[j].className]);
          }
        }
      }
      const bandRect = rect(band);
      const outside = groups.filter(node => {
        const r = rect(node);
        return r.left < bandRect.left - 1 || r.right > bandRect.right + 1 ||
          r.top < bandRect.top - 1 || r.bottom > bandRect.bottom + 1;
      }).map(node => node.className);
      const clipped = [...band.querySelectorAll(
        '.control-status-badge, .control-auth-open, .control-restore-button, ' +
        '.control-close, .control-operator-details > summary, ' +
        '.control-state-label, .control-state-value, .control-state-sub'
      )].filter(visible).filter(node =>
        node.scrollWidth > node.clientWidth + 1 ||
        node.scrollHeight > node.clientHeight + 1
      ).map(node => ({cls: node.className, id: node.id,
        text: node.innerText.slice(0, 80)}));
      const rows = ['.control-toolbar-row1', '.control-toolbar-row2',
        '.control-toolbar-row3'].map(sel => rect(band.querySelector(sel)));
      const warning = getComputedStyle(document.documentElement)
        .getPropertyValue('--warning').trim();
      const probe = document.createElement('span');
      probe.style.color = warning;
      document.body.append(probe);
      const warningRgb = getComputedStyle(probe).color;
      probe.remove();
      const stateColor = getComputedStyle(
        document.querySelector('#control-operator-state')).color;
      const badgeColor = getComputedStyle(
        document.querySelector('#control-status-badge')).color;
      const labelSize = parseFloat(getComputedStyle(
        document.querySelector('.control-state-label')).fontSize);
      const valueSize = parseFloat(getComputedStyle(
        document.querySelector('.control-state-value')).fontSize);
      const badgeSize = parseFloat(getComputedStyle(
        document.querySelector('#control-status-badge')).fontSize);
      return {
        bandHeight: band.getBoundingClientRect().height,
        bandOverflowX: band.scrollWidth - band.clientWidth,
        panelOverflowX: panel.scrollWidth - panel.clientWidth,
        pageOverflowX: document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
        overlapsFound, outside, clipped,
        rowTops: rows.map(r => Math.round(r.top)),
        rowsOrdered: rows[0].bottom <= rows[1].top + 1 &&
          rows[1].bottom <= rows[2].top + 1,
        responseVisible: Boolean(response && visible(response)),
        responsePlots: document.querySelectorAll(
          '#control-response-plots .response-plot').length,
        stateColor, badgeColor, warningRgb,
        labelSize, valueSize, badgeSize,
        state: document.getElementById('control-operator-bar')?.dataset.operatorState,
      };
    }""")
    assert metrics["state"] == "restoration_only", (width, theme, metrics)
    assert metrics["bandOverflowX"] <= 1, (width, theme, metrics)
    assert metrics["panelOverflowX"] <= 1, (width, theme, metrics)
    assert metrics["pageOverflowX"] <= 1, (width, theme, metrics)
    assert not metrics["overlapsFound"], (width, theme, metrics)
    assert not metrics["outside"], (width, theme, metrics)
    assert not metrics["clipped"], (width, theme, metrics)
    assert metrics["rowsOrdered"], (width, theme, metrics)
    assert metrics["responseVisible"], (width, theme, metrics)
    assert metrics["responsePlots"] >= 1, (width, theme, metrics)
    if width >= 960:
        assert 80 <= metrics["bandHeight"] <= 105, (
            width, theme, metrics)
    else:
        assert metrics["bandHeight"] < 260, (width, theme, metrics)
    assert metrics["stateColor"] == metrics["warningRgb"], (
        width, theme, metrics)
    assert metrics["badgeColor"] == metrics["warningRgb"], (
        width, theme, metrics)
    assert metrics["labelSize"] >= 8.0, metrics
    assert metrics["valueSize"] >= 9.0, metrics
    assert metrics["badgeSize"] >= 8.5, metrics


def test_browser_operator_bar_compact_themes_widths_and_response(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page, max_commands="4", duration="20")
                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                page.locator("#control-bup-number").fill("120")
                page.locator("#control-bup-number").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Bup 120 W applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                page.wait_for_function("""() => document.getElementById(
                    'control-operator-bar')?.dataset.operatorState === 'restoration_only'""",
                    timeout=10000)
                page.wait_for_function("""() => document.querySelectorAll(
                    '#control-response-plots .response-plot').length >= 1""",
                    timeout=15000)
                _open_control_details(page)

                assert page.locator("#compact-console").count() == 0
                for width in (420, 760, 960, 1440, 1920):
                    page.set_viewport_size({"width": width, "height": 1000})
                    for theme in ("dark", "light", "instrument"):
                        page.evaluate("""theme => {
                          for (let n = 0; n < 4 &&
                               document.documentElement.dataset.theme !== theme; n++)
                            document.querySelector('#theme-toggle').click();
                        }""", theme)
                        page.wait_for_function(
                            "theme => document.documentElement.dataset.theme === theme",
                            arg=theme, timeout=3000)
                        page.wait_for_timeout(80)
                        _assert_status_bar_geometry(page, width, theme)
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()

def _phase2c_bound_manager_apply(manager, device_id, payload=None):
    """Test-only legacy direct adapter; the server still requires real binding."""
    with manager._lock:
        session = manager._sessions.get(device_id)
        session_id = session.get("session_id") if session else None
        review = ((session.get("last_review") or {}).get("review_id")
                  if session else None)
    if session_id and not review:
        reviewed = manager.review(device_id, {})
        review = (reviewed.get("review") or {}).get("review_id")
    body = dict(payload or {})
    body.setdefault("expected_device_id", device_id)
    body.setdefault("expected_review_id", review)
    body.setdefault("expected_session_id", session_id)
    return manager.apply(device_id, body)
