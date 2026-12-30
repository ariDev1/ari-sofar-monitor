"""Browser presentation for Viewer fresh-with-limitations telemetry (synthetic)."""
from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

from nav_helpers import open_drawer
from test_workspace_browser import workspace_service  # noqa: F401


LIMITATION_LABEL = (
    "BMS interface refused by inverter — telemetry degraded "
    "(bms_system_mask, Modbus exception 0x03)"
)


def _fulfill_modified(route, mutate):
    response = route.fetch()
    payload = response.json()
    mutate(payload)
    route.fulfill(
        status=response.status, content_type="application/json",
        body=json.dumps(payload))


def test_viewer_shows_device_refused_degraded_as_fresh_with_limitations(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    device_id = workspace_service["first"].id
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)

        def diagnostics_route(route):
            if f"/devices/{device_id}/diagnostics" not in route.request.url:
                route.continue_()
                return

            def mutate(payload):
                payload.update({
                    "fresh": True,
                    "freshness_state": "fresh_with_limitations",
                    "fresh_with_limitations": True,
                    "degraded": True,
                    "limitations": ["bms_system_mask_device_refused_0x03"],
                    "limitation_labels": [LIMITATION_LABEL],
                    "limitation_label": LIMITATION_LABEL,
                    "degraded_blocks": ["bms_system_mask"],
                    "last_communication_failure": None,
                    "worker_running": True,
                    "age_seconds": 0.0,
                })
                acquisition = payload.get("acquisition") or {}
                acquisition.update({"actual": "online", "requested": True})
                payload["acquisition"] = acquisition
                communication = payload.get("communication") or {}
                communication.update({
                    "state": "degraded",
                    "fresh": True,
                    "freshness_state": "fresh_with_limitations",
                    "fresh_with_limitations": True,
                    "degraded": True,
                    "limitations": ["bms_system_mask_device_refused_0x03"],
                    "limitation_labels": [LIMITATION_LABEL],
                    "limitation_label": LIMITATION_LABEL,
                    "degraded_blocks": ["bms_system_mask"],
                })
                payload["communication"] = communication

            _fulfill_modified(route, mutate)

        def latest_route(route):
            if f"/devices/{device_id}/latest" not in route.request.url:
                route.continue_()
                return

            def mutate(payload):
                now = datetime.now(timezone.utc).isoformat()
                payload.update({
                    "freshness_state": "fresh_with_limitations",
                    "fresh_with_limitations": True,
                    "degraded": True,
                    "limitations": ["bms_system_mask_device_refused_0x03"],
                    "limitation_labels": [LIMITATION_LABEL],
                    "limitation_label": LIMITATION_LABEL,
                    "degraded_blocks": ["bms_system_mask"],
                })
                cycle = payload.get("cycle") or {}
                cycle.update({
                    "started_at": now,
                    "completed_at": now,
                    "communication_outcome": "degraded",
                    "cycle_outcome": "degraded",
                    "freshness_state": "fresh_with_limitations",
                })
                payload["cycle"] = cycle
                if isinstance(payload.get("snapshot"), dict):
                    payload["snapshot"]["generated_at"] = now
                    payload["snapshot"]["cycle_started_at"] = now
                    payload["snapshot"]["cycle_completed_at"] = now
                    payload["snapshot"]["freshness_state"] = \
                        "fresh_with_limitations"
                    payload["snapshot"]["limitations"] = [
                        "bms_system_mask_device_refused_0x03"]
                    payload["snapshot"]["limitation_labels"] = [
                        LIMITATION_LABEL]
                    payload["snapshot"]["degraded_blocks"] = [
                        "bms_system_mask"]

            _fulfill_modified(route, mutate)

        page.route("**/diagnostics", diagnostics_route)
        page.route("**/latest*", latest_route)
        page.goto(workspace_service["url"])
        page.locator("#device-select option").nth(1).wait_for(
            state="attached", timeout=20000)
        page.wait_for_function(
            "() => document.getElementById('device-state')?.textContent "
            "=== 'Fresh with limitations'", timeout=20000)
        state = page.locator("#device-state")
        assert state.inner_text() == "Fresh with limitations"
        title = state.get_attribute("title") or ""
        assert "distinct from inverter operating-state code" in title
        assert "BMS interface refused by inverter" in title
        assert "bms_system_mask" in title
        assert "telemetry degraded" in title
        chip_text = page.locator("#device-chips").inner_text()
        assert "Fresh with limitations" in chip_text
        assert "Stale" not in chip_text
        assert page.locator("#diag-summary").inner_text() == \
            "Fresh with limitations"
        # Fresh blocks remain non-stale while the limitation is displayed.
        assert page.locator('[data-channel="battery1_power"]').first.get_attribute(
            "data-stale") == "false"
        open_drawer(page, "diagnostics")
        drawer = page.locator("#diagnostics-body")
        drawer.get_by_text(
            "BMS interface refused by inverter", exact=False).first.wait_for(
                timeout=10000)
        text = drawer.inner_text().lower()
        assert "freshness state" in text
        assert "fresh_with_limitations" in text
        assert "bms_system_mask" in text
        assert "degraded" in text
        assert not errors, errors
        page.close()
        browser.close()
