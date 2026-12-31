"""Focused browser acceptance for Phase 4B compact EMS panel and transfer UI.

Runs against isolated temporary databases and loopback controller/owner
fixtures only; no production tunnel, gateway, inverter or serial port is used.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from ari_sofar.web.ems_controller import EmsControllerProxy
from test_ems_controller_viewer import (
    _controller_with_snapshot, _write_api_tokens, _write_transfer_evidence,
)
from test_interactive_control_browser import _start_control_service


def test_compact_ems_panel_960px_and_verified_transfer_ui(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    import os
    browsers_dir = Path(os.environ.get(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path.home() / ".cache/ms-playwright")))
    if not browsers_dir.is_dir() or not any(browsers_dir.glob("chromium*")):
        pytest.skip("Playwright Chromium browser is not installed")
    service = _start_control_service(tmp_path, with_template=False)
    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    controller, owner, clock, owner_transport, status_token, config_token = \
        _controller_with_snapshot(controller_dir)
    controller.run_cycle()
    controller_calls = len(owner_transport.calls)
    from ari_sofar.ems_controller.api import StatusApi
    api = StatusApi(controller.config.api, controller).start()
    config_path = tmp_path / "monitor.toml"
    config_path.write_text(f'''[ems_controller]
enabled = true
address = "127.0.0.1"
port = {api.port}
status_token_file = "{status_token}"
config_token_file = "{config_token}"
use_tls = false
network_timeout_s = 4.0
''')
    proxy = EmsControllerProxy.from_config_path(config_path)
    service["runtime"].ems_controller_proxy = proxy
    observed = datetime.now(timezone.utc)
    manual_values = _write_transfer_evidence(
        service["production"], observed=observed)
    try:
        with playwright.sync_playwright() as tool:
            try:
                browser = tool.chromium.launch()
            except Exception as exc:
                if "Executable doesn't exist" in str(exc) or \
                        "playwright install" in str(exc):
                    pytest.skip("Playwright Chromium browser is not installed")
                raise
            page = browser.new_page(viewport={"width": 960, "height": 960})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.goto(service["url"])
            page.locator("#device-select option").nth(1).wait_for(
                state="attached", timeout=20000)
            page.locator("#control-open").click()
            page.locator("#inverter-control-panel").wait_for(
                state="visible", timeout=10000)
            page.locator("#control-unified-overview").wait_for(
                state="visible", timeout=10000)
            panel = page.locator("#ems-controller-panel")
            panel.wait_for(state="visible", timeout=10000)
            page.wait_for_function(
                "() => document.getElementById('unified-ownership')"
                "?.dataset.ownership !== 'unknown'", timeout=10000)
            # At 960 px viewport width the panel stays within the page width and
            # the operator-first default fits comfortably without internal scroll.
            geometry = page.evaluate("""() => {
              const panel = document.getElementById('inverter-control-panel');
              const workspace = document.getElementById('inverter-control-panel');
              const rect = panel.getBoundingClientRect();
              const workspaceRect = workspace.getBoundingClientRect();
              return {
                width: rect.width, height: rect.height,
                workspaceWidth: workspaceRect.width,
                viewportWidth: window.innerWidth,
                scrollWidth: panel.scrollWidth,
                clientWidth: panel.clientWidth,
                workspaceScrollWidth: workspace.scrollWidth,
                workspaceClientWidth: workspace.clientWidth,
              };
            }""")
            assert geometry["width"] <= geometry["viewportWidth"]
            assert geometry["workspaceWidth"] <= geometry["viewportWidth"]
            assert geometry["scrollWidth"] <= geometry["clientWidth"] + 1
            assert (geometry["workspaceScrollWidth"] <=
                    geometry["workspaceClientWidth"] + 1)
            assert geometry["height"] < 560
            # Diagnostic/session details are collapsed by default.
            outer = page.locator("#control-details-diagnostics")
            assert outer.count() == 1
            assert not outer.evaluate("node => node.open")
            assert page.locator(".ems-hero").is_hidden()
            assert page.locator(".ems-settings").is_hidden()
            outer.locator(":scope > summary").click()
            page.wait_for_function(
                "() => document.getElementById('control-details-diagnostics')?.open === true",
                timeout=5000)
            page.locator(".ems-hero").wait_for(state="visible", timeout=10000)
            # Diagnostic detail is available under Details / Diagnostics.
            assert "Battery" in page.locator("#ems-battery-summary").inner_text()
            assert "Protection" in page.locator("#ems-protection-warning").inner_text()
            assert "Acquisition" in page.locator("#ems-acquisition-health").inner_text()
            assert page.locator("#ems-manual-control-open").is_visible()
            assert page.locator("#ems-transfer-to-ems").is_hidden()
            assert page.locator("#unified-profile-edit-toggle").is_hidden()
            assert page.locator("#ems-execution-state").is_visible()
            assert "Monitoring" in page.locator("#ems-execution-state").inner_text()
            for action_id in ("ems-start-ems", "ems-transfer-activate",
                              "ems-pause-ems", "ems-reconcile"):
                assert page.locator(f"#{action_id}").count() == 1
                assert page.locator(f"#{action_id}").is_disabled()
            # Existing guarded EMS functions are exposed in the current EMS
            # interface without duplicating command implementations; in clean
            # monitoring all are disabled with their exact reasons.
            guarded = page.locator("#ems-guarded-actions")
            assert guarded.count() == 1
            for action_id in (
                    "ems-apply-feed-in-limit", "ems-restore-feed-in-limit",
                    "ems-apply-power-factor", "ems-restore-power-factor",
                    "ems-apply-peak-shaving-thresholds",
                    "ems-restore-peak-shaving-thresholds",
                    "ems-set-operating-mode", "ems-restore-operating-mode"):
                assert page.locator(f"#{action_id}").count() == 1
                assert page.locator(f"#{action_id}").is_disabled()
            assert "0..500 W" in page.locator("#ems-guarded-actions").inner_text()
            assert "100..65535 W" in page.locator("#ems-guarded-actions").inner_text()
            for section in ("acquisition", "technical", "editor", "events"):
                details = page.locator(f"details[data-section='{section}']")
                assert details.count() == 1
                assert not details.evaluate("node => node.open")
            # Local hides Manual-only save action and EMS profile editor.
            assert page.locator(".ems-settings").is_hidden()
            # No raw JSON dump in the primary panel or events.
            assert '{"' not in page.locator("#control-unified-overview").inner_text()
            # Collapsible acquisition details remain available on demand.
            acquisition = page.locator("details[data-section='acquisition']")
            acquisition.locator("summary").click()
            assert acquisition.evaluate("node => node.open")
            assert "ownership" in acquisition.inner_text().lower()
            acquisition.locator("summary").click()

            # Selecting Manual exposes the Save current settings to EMS action.
            page.locator("#ems-manual-control-open").click()
            page.wait_for_function(
                "() => document.getElementById('control-body')"
                "?.dataset.controlMode === 'manual'", timeout=15000)
            page.locator("#control-auth-modal").wait_for(
                state="visible", timeout=5000)
            page.locator("#control-auth-close").click()
            page.wait_for_function(
                "() => document.getElementById('control-body')"
                "?.dataset.controlMode === 'manual'", timeout=5000)
            save = page.locator("#ems-transfer-to-ems")
            assert save.is_visible()
            assert save.inner_text().strip() == "Save current settings to EMS"
            save.click()
            modal = page.locator("#control-ems-transfer-modal")
            modal.wait_for(state="visible", timeout=10000)
            page.locator("#control-ems-transfer-confirm").wait_for(
                state="visible", timeout=10000)
            body_text = page.locator("#control-ems-transfer-body").inner_text()
            assert "existing ems stored" in body_text.lower()
            assert "proposed manual" in body_text.lower()
            assert "pending drafts are not copied" in body_text.lower()
            assert "no inverter command" in body_text.lower()
            for label in ("Operating mode", "Grid power target",
                          "Battery minimum", "Maximum battery charging power",
                          "Command timeout", "Timeout action"):
                assert label in body_text, (label, body_text)
            assert "Gdes" not in body_text and "Blo" not in body_text
            assert "Bup" not in body_text
            assert "{" not in body_text
            evidence_details = page.locator("#control-ems-transfer-evidence")
            assert evidence_details.count() == 1
            assert not evidence_details.evaluate("node => node.open")
            evidence_details.locator("summary").click()
            assert "0/0 compatible" in evidence_details.inner_text()
            confirm = page.locator("#control-ems-transfer-confirm")
            assert confirm.is_enabled()
            confirm.click()
            page.wait_for_function(
                "() => /Stored EMS profile updated and verified|Already matches the stored EMS profile/.test(document.getElementById('control-ems-transfer-body')?.textContent || '')",
                timeout=15000)
            success = page.locator("#control-ems-transfer-body").inner_text()
            assert "Previous profile preserved for rollback" in success
            assert "no inverter command sent" in success
            assert "restoration unchanged" in success
            assert "control authority unchanged" in success
            assert "{" not in success
            page.locator("#control-ems-transfer-done").click()
            assert controller.configuration_payload()["desired"] == manual_values
            assert controller.configuration_payload()["previous_profile"]["desired"]["blo_w"] == 100
            assert len(owner_transport.calls) == controller_calls
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        api.stop()
        controller.close()
        owner.close()
        service["stop"]()
