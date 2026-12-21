"""Browser acceptance: live Emonio, capability maturity, profiles and EMS advisory UI."""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3

import pytest

from ari_sofar.control.profiles import ControlProfileRepository, build_control_profile
from ari_sofar.ems.config import (EmsConfig, EmsDeviceConfig, EmsEmonioConfig,
                                  EmsLimits)
from ari_sofar.ems.regulation import SupervisedRegulationConfig
from ari_sofar.web.keys import RUNTIME
from test_emonio_viewer_api import _ViewerServer
from test_interactive_control_browser import _start_control_service


def _services_config(tmp_path, viewer_url, *, regulation_enabled=True):
    return EmsConfig(
        enabled=True, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / "capability-browser-ems.sqlite"),
        retention_hours=24,
        limits=EmsLimits(max_charge_w=1000, max_discharge_w=1000,
                         max_grid_import_w=2000, max_grid_export_w=2000,
                         soc_min_pct=10, soc_max_pct=95,
                         battery_min_temperature_c=0,
                         battery_max_temperature_c=45),
        devices={},
        strategies={},
        emonio=EmsEmonioConfig(enabled=True, viewer_url=viewer_url,
                               device_id="emonio-test", max_age_s=300),
        regulation=SupervisedRegulationConfig(
            enabled=regulation_enabled, target_pcc_w=0, deadband_w=10,
            max_step_w=100, min_update_interval_s=1.0,
            require_independent_emonio=True,
            independent_emonio_max_abs_difference_w=5000,
            required_operating_mode=3),
    )


def test_viewer_shows_live_emonio_and_sofar_simultaneously_with_provenance(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    viewer_server = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.2))
    service = _start_control_service(tmp_path, with_template=True)
    service["runtime"].ems_config = _services_config(
        tmp_path, viewer_server.url, regulation_enabled=False)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 950})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.goto(service["url"])
            page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
            page.locator("#history-plot circle").first.wait_for(timeout=20000)
            page.wait_for_function(
                "() => document.getElementById('emonio-status-badge')?.dataset.status === 'available'",
                timeout=15000)
            assert page.locator("#emonio-strip").is_visible()
            assert "Fresh: yes" in page.locator("#emonio-freshness").inner_text()
            assert "A→L1" in page.locator("#emonio-phase-note").inner_text()
            assert "B→L2" in page.locator("#emonio-phase-note").inner_text()
            assert "emonio-test" in page.locator("#emonio-device-note").inner_text()
            assert "inverter_home" in page.locator("#emonio-sofar-label").inner_text()
            # SOFAR PCC P and independent Emonio P/Q are visible in the same compact strip.
            page.wait_for_function(
                "() => document.querySelector('[data-emonio-p=\"total\"]')?.textContent?.includes('103')",
                timeout=10000)
            table_text = page.locator("#emonio-compare-table").inner_text()
            for expected in ("SOFAR PCC active power P", "Emonio active P", "Emonio reactive Q"):
                assert expected in table_text
            assert "W" in page.locator('[data-emonio-p="total"]').inner_text()
            assert "var" in page.locator('[data-emonio-q="total"]').inner_text()
            assert "live" in page.locator("#emonio-provenance-line").inner_text().lower()
            page.locator("#emonio-open").click()
            page.locator("#emonio-drawer").wait_for(state="visible", timeout=5000)
            drawer_text = page.locator("#emonio-drawer-body").inner_text()
            for expected in ("Freshness, phase alignment and provenance",
                             "Viewer source", "emonio-test", "Phase alignment",
                             "A", "L1", "Sign conventions", "Boundary / sync note",
                             "existing_emonio_viewer_local_http_api",
                             "P3-3.0.79-verified"):
                assert expected in drawer_text, expected
            assert page.locator("#emonio-detail-table tbody tr").count() >= 7
            page.locator("#emonio-drawer-close").click()
            page.locator("#emonio-drawer").wait_for(state="hidden", timeout=5000)
            # Emonio Viewer was contacted read-only over HTTP GET only.
            assert {method for method, _ in viewer_server.requests} == {"GET"}
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        viewer_server.close()
        service["stop"]()


def test_control_maturity_profiles_compare_reproduce_and_ems_advisory_ui(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    viewer_server = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=0.2))
    service = _start_control_service(tmp_path, with_template=True)
    runtime = service["runtime"]
    runtime.ems_config = _services_config(
        tmp_path, viewer_server.url, regulation_enabled=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1050})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.goto(service["url"])
            page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
            page.locator("#control-open").click()
            page.locator("#control-settings-card").wait_for(state="visible", timeout=10000)
            page.locator("#control-operator-details > summary").click()
            page.locator("#control-extensions-open").click()
            page.locator("#control-extensions-drawer").wait_for(state="visible", timeout=5000)
            page.locator("#control-capability-profiles").wait_for(state="attached", timeout=10000)
            # --- Control maturity audit: implemented / commissioned / unavailable / firmware-restricted
            page.locator("#control-maturity-card > summary").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#control-maturity-rows tr[data-entry-id]').length > 10",
                timeout=15000)
            summary = page.locator("#control-maturity-summary").inner_text()
            assert "reviewed functions" in summary
            assert page.locator("#control-maturity-rows tr[data-entry-id='operating_mode_self_use_passive']").get_attribute("data-maturity") == "commissioned"
            unbalanced = page.locator("#control-maturity-rows tr[data-entry-id='unbalanced_support']")
            assert unbalanced.get_attribute("data-maturity") == "implemented_blocked"
            unbalanced_text = unbalanced.inner_text()
            assert "Implemented" in unbalanced_text and "Unavailable now" in unbalanced_text
            assert "0x04" in unbalanced_text
            assert "Firmware-restricted/finding" in page.locator("#control-maturity-rows tr[data-entry-id='feed_in_limitation']").inner_text()
            pcc_bias = page.locator("#control-maturity-rows tr[data-entry-id='pcc_power_bias']")
            assert pcc_bias.get_attribute("data-maturity") in ("unavailable", "firmware_restricted")
            pcc_bias_text = pcc_bias.inner_text()
            assert "Not implemented" in pcc_bias_text and "Unavailable now" in pcc_bias_text
            assert "Firmware-restricted/finding" in pcc_bias_text
            assert "0x1069" in pcc_bias_text
            assert page.locator("#control-maturity-rows tr[data-entry-id='passive_watchdog_fallback']").get_attribute("data-maturity") in ("unavailable", "firmware_restricted")
            # Filter separates commissioned and unavailable/firmware functions.
            page.locator("#control-maturity-filter").select_option("commissioned")
            page.wait_for_timeout(100)
            ids = page.locator("#control-maturity-rows tr[data-entry-id]").evaluate_all(
                "rows => rows.map(r => r.dataset.entryId)")
            assert "operating_mode_self_use_passive" in ids
            assert "unbalanced_support" not in ids
            page.locator("#control-maturity-filter").select_option("unavailable")
            page.wait_for_timeout(100)
            ids = page.locator("#control-maturity-rows tr[data-entry-id]").evaluate_all(
                "rows => rows.map(r => r.dataset.entryId)")
            assert "pcc_power_bias" in ids
            assert "operating_mode_self_use_passive" not in ids
            page.locator("#control-maturity-filter").select_option("all")

            # --- Configuration profiles: save, inspect, compare, prepare reproduction
            page.locator("#control-profiles-card > summary").click()
            page.locator("#profile-name").fill("ui-baseline")
            page.locator("#profile-label").fill("UI baseline")
            page.locator("#profile-notes").fill("saved from Viewer")
            page.locator("#profile-save").click()
            page.wait_for_function(
                "() => /Saved ui-baseline/.test(document.getElementById('profile-status')?.textContent || '')",
                timeout=10000)
            assert page.locator("#profile-list button[data-profile-name='ui-baseline']").count() == 1
            page.wait_for_function(
                "() => document.querySelectorAll('#profile-detail-content tbody tr').length > 8",
                timeout=10000)
            detail_text = page.locator("#profile-detail").inner_text()
            for expected in ("ui-baseline", "UI baseline", "saved from Viewer", "energy_storage_mode"):
                assert expected in detail_text
            # Create a distinct saved target profile using the same local repository.
            manager = runtime.interactive_control
            state = manager.state(service["home"].id)
            target_state = copy.deepcopy(state)
            for item in target_state["parameters"]:
                if item["key"] == "energy_storage_mode":
                    item["actual_physical_value"] = 3
                    item["actual_raw_words"] = [3]
                elif item["key"] == "bup_w":
                    item["actual_physical_value"] = 120
                    item["actual_raw_words"] = [0, 120]
            target_profile = build_control_profile(
                target_state, name="ui-target", label="UI target",
                notes="synthetic target for comparison")
            repo = ControlProfileRepository(Path(runtime.queries.path).with_name("ari-sofar-control-profiles"))
            repo.save(target_profile)
            page.locator("#profile-refresh").click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('#profile-list button')].some(b => b.dataset.profileName === 'ui-target')",
                timeout=10000)
            page.locator("#profile-compare-left").select_option("ui-baseline")
            page.locator("#profile-compare-right").select_option("ui-target")
            page.locator("#profile-compare").click()
            page.wait_for_function(
                "() => /1 difference|2 difference|3 difference/.test(document.getElementById('profile-compare-status')?.textContent || '')",
                timeout=10000)
            comparison_text = page.locator("#profile-compare-result").inner_text()
            assert "energy_storage_mode" in comparison_text
            assert "bup_w" in comparison_text
            assert "physical transmission" in comparison_text.lower()
            page.locator("#profile-reproduce-target").select_option("ui-target")
            page.locator("#profile-reproduce").click()
            page.wait_for_function(
                "() => /Prepared advisory plan/.test(document.getElementById('profile-reproduce-status')?.textContent || '')",
                timeout=10000)
            plan_text = page.locator("#profile-reproduce-result").inner_text()
            plan_lower = plan_text.lower()
            for expected in ("ordered advisory steps", "operating_mode", "passive_schedule",
                             "0x1110/1", "0x1187/6", "encoded words", "nothing transmitted"):
                assert expected in plan_lower, expected

            # --- EMS advisory inspection: blocked first, then a ready advisory proposal
            page.locator("#control-ems-advisory-card > summary").click()
            page.wait_for_function(
                "() => /blocked/.test(document.getElementById('control-ems-advisory-summary')?.textContent || '')",
                timeout=15000)
            advisory_text = page.locator("#control-ems-advisory-content").inner_text()
            advisory_lower = advisory_text.lower()
            assert "advisory only" in advisory_lower and "no write path" in advisory_lower
            assert "passive_mode_required" in advisory_text
            assert "inspection only" in advisory_lower
            assert "physical write capability" in advisory_lower
            # Update the synthetic persisted mode auxiliary evidence to Passive (3),
            # then refresh the on-demand read-only advisory evaluation in the Viewer.
            production = service["production"]
            now = datetime.now(timezone.utc).isoformat()
            with sqlite3.connect(production) as db:
                rows = db.execute(
                    """SELECT v.value_id, v.value_json FROM auxiliary_values v
                       JOIN auxiliary_blocks b ON b.block_id = v.block_id
                       JOIN auxiliary_snapshots s ON s.snapshot_id = b.snapshot_id
                       WHERE s.device_id=? AND b.parameter_id='energy_storage_mode'
                       ORDER BY b.response_received_at DESC LIMIT 1""",
                    (service["home"].id,)).fetchall()
                assert rows
                value_id, value_json = rows[0]
                payload = json.loads(value_json)
                field = payload["fields"]["energy_storage_mode"]
                field["value"] = 3
                field["raw_words"] = [3]
                db.execute("UPDATE auxiliary_values SET value_json=? WHERE value_id=?",
                           (json.dumps(payload), value_id))
                db.execute("UPDATE auxiliary_blocks SET response_received_at=? WHERE block_id IN (SELECT block_id FROM auxiliary_blocks WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots WHERE device_id=?))", (now, service["home"].id))
                db.commit()
            page.locator("#control-ems-advisory-refresh").click()
            page.wait_for_function(
                "() => /proposal_ready/.test(document.getElementById('control-ems-advisory-summary')?.textContent || '')",
                timeout=15000)
            ready_text = page.locator("#control-ems-advisory-content").inner_text()
            ready_lower = ready_text.lower()
            assert "advisory pending proposal" in ready_lower
            assert "gdes (w)" in ready_lower and "blo (w)" in ready_lower and "bup (w)" in ready_lower
            assert "prepared control proposal body" in ready_lower
            assert "physical_transmission" in ready_text and "false" in ready_lower
            assert "control-ems-advisory-apply" not in page.locator("#control-ems-advisory-card").inner_html()
            assert "inspection only" in ready_lower
            # No physical writes were transmitted by any of the UI actions.
            assert service["fake_client"].writes == []
            assert service["manager"].state(service["home"].id)["session"] is None

            # --- Guarded transfer buttons: refusal without a session, then
            # proposal-only transfer into an existing authorized session.
            profile_transfer = page.locator("#profile-reproduce-transfer")
            profile_transfer.wait_for(state="visible", timeout=5000)
            assert profile_transfer.is_enabled()
            profile_transfer.click()
            page.wait_for_function(
                "() => /Transfer refused/.test(document.getElementById('profile-reproduce-transfer-status')?.textContent || '')",
                timeout=10000)
            advisory_transfer = page.locator("#control-ems-advisory-transfer")
            advisory_transfer.wait_for(state="visible", timeout=5000)
            # Wait until advisory reload has enabled transfer (ready + change requested).
            page.wait_for_function("""() => {
              const button = document.getElementById('control-ems-advisory-transfer');
              return button && !button.disabled;
            }""", timeout=10000)
            advisory_transfer.click()
            page.wait_for_function(
                "() => /Transfer refused/.test(document.getElementById('control-ems-advisory-transfer-status')?.textContent || '')",
                timeout=10000)
            assert service["fake_client"].writes == []
            assert service["manager"].state(service["home"].id)["session"] is None

            session_start = page.evaluate("""async deviceId => (await (await fetch(
                `/api/v1/ems/devices/${deviceId}/control/session`, {
                  method: 'POST', headers: {'Content-Type': 'application/json'},
                  body: JSON.stringify({operator: 'browser-transfer-operator',
                                        experiment_id: 'browser-transfer'})
                })).json())""", service["home"].id)
            assert session_start["request_status"] == "success", session_start
            profile_transfer.click()
            page.wait_for_function(
                "() => /Transferred ui-target/.test(document.getElementById('profile-reproduce-transfer-status')?.textContent || '')",
                timeout=10000)
            profile_transfer_status = page.locator("#profile-reproduce-transfer-status").inner_text()
            assert "physical_transmission=false" in profile_transfer_status
            state_after_profile = service["manager"].state(service["home"].id)
            assert state_after_profile["session"]["proposed_values"]["energy_storage_mode"] == 3
            assert state_after_profile["session"]["proposed_values"]["bup_w"] == 120
            assert state_after_profile["session"]["last_review"] is None
            assert state_after_profile["session"].get("last_apply") is None
            assert service["fake_client"].writes == []

            advisory_transfer.click()
            page.wait_for_function(
                "() => /Transferred advisory proposal/.test(document.getElementById('control-ems-advisory-transfer-status')?.textContent || '')",
                timeout=10000)
            advisory_transfer_status = page.locator("#control-ems-advisory-transfer-status").inner_text()
            assert "physical_transmission=false" in advisory_transfer_status
            state_after_advisory = service["manager"].state(service["home"].id)
            advisory_proposed = state_after_advisory["session"]["proposed_values"]
            assert advisory_proposed["energy_storage_mode"] == 3
            assert isinstance(advisory_proposed["gdes_w"], int)
            assert state_after_advisory["session"]["last_review"] is None
            assert state_after_advisory["session"].get("last_apply") is None
            assert service["fake_client"].writes == []
            # Existing guarded panel reacted to the transfer event without
            # reviewing, applying or transmitting anything.
            page.wait_for_function(
                "() => /Advisory values transferred/.test(document.getElementById('control-message')?.textContent || '')",
                timeout=10000)
            session_end = page.evaluate("""async deviceId => (await (await fetch(
                `/api/v1/ems/devices/${deviceId}/control/session/end`, {
                  method: 'POST', headers: {'Content-Type': 'application/json'},
                  body: '{}'
                })).json())""", service["home"].id)
            assert session_end["request_status"] == "success", session_end
            assert service["manager"].state(service["home"].id)["session"] is None
            assert service["fake_client"].writes == []
            # The two intentional no-session refusals return HTTP 409, which
            # Chromium reports as network resource errors; no other errors.
            unexpected = [item for item in errors
                          if "status of 409 (Conflict)" not in item]
            assert not unexpected, unexpected
            assert len(errors) == 2, errors
            page.close()
            browser.close()
    finally:
        viewer_server.close()
        service["stop"]()
