"""Phase 10B compatibility, conditional safety and legacy-controller guards."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from test_commissioning_baseline import _control_service


def test_conditional_summary_never_304_when_safety_evidence_expires(tmp_path):
    app, home, db, manager, gateway, auth = _control_service(tmp_path)
    auth.unlink(missing_ok=True)

    async def run():
        async with TestClient(TestServer(app)) as client:
            base = f"/api/v1/ems/devices/{home.id}/control?view=summary"
            first = await client.get(base)
            assert first.status == 200
            first_data = json.loads(await first.read())
            etag = first.headers.get("ETag")
            assert etag
            unchanged = await client.get(
                base, headers={"If-None-Match": etag})
            assert unchanged.status == 304

            old = (datetime.now(timezone.utc) -
                   timedelta(days=2)).isoformat()
            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE cycles SET started_at=?, completed_at=?",
                    (old, old))
                for table in ("blocks", "measurements"):
                    conn.execute(
                        f"UPDATE {table} SET request_started_at=?, "
                        "response_received_at=?", (old, old))
                conn.execute(
                    "UPDATE auxiliary_snapshots SET started_at=?, "
                    "completed_at=?", (old, old))
                conn.execute(
                    "UPDATE auxiliary_blocks SET request_started_at=?, "
                    "response_received_at=?", (old, old))
                conn.commit()

            expired = await client.get(
                base, headers={"If-None-Match": etag})
            assert expired.status == 200
            assert expired.headers.get("ETag") != etag
            expired_data = json.loads(await expired.read())
            assert expired_data["summary"] is True
            # Fresh authoritative response exposes safety degradation instead of
            # serving the cached control body.
            blockers = expired_data.get("readiness", {}).get("blockers") or []
            assert blockers
            assert expired_data["readiness"]["overall_status"] != (
                first_data["readiness"]["overall_status"]) or blockers

    asyncio.run(run())


def test_legacy_controller_ui_guards_stored_edits_and_warns(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from test_interactive_control_browser import _start_control_service
    from test_phase9c_operator_workflow_browser import _FakeEmsProxy

    class ExactLegacyProxy(_FakeEmsProxy):
        """Shape matching documented deployed 3b1f6cf controller response."""
        def control_payload(self):
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": False,
                "error": {"category": "controller_unavailable",
                          "message": "legacy controller does not expose unified control"},
                "control": None,
                "physical_write_capability": False,
            }

        def status_payload(self, *, events_limit=50):
            payload = super().status_payload(events_limit=events_limit)
            execution = payload["controller"]["execution"]
            for key in (
                    "active_profile", "pending_reference_change",
                    "pending_reference_change_fields",
                    "restoration_write_reserve", "normal_write_headroom",
                    "restart_recovery_writes_note"):
                execution.pop(key, None)
            execution["actions"].pop("activate-reference", None)
            return payload

    service = _start_control_service(tmp_path)
    service["runtime"].ems_controller_proxy = ExactLegacyProxy()
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1100, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#control-open").click()
                page.locator("#inverter-control-panel").wait_for(
                    state="visible", timeout=10000)
                page.locator("#control-details-diagnostics > summary").click()
                warning = page.locator("#ems-legacy-compatibility-warning")
                warning.wait_for(state="visible", timeout=10000)
                assert "active-profile/pending-reference" in warning.inner_text()
                editor = page.locator("details[data-section='editor']")
                if not editor.evaluate("element => element.open"):
                    editor.locator("summary").click()
                assert page.locator(
                    "#ems-config-form input[name='blo_w']").is_disabled()
                assert page.locator(
                    "#ems-config-form button[type='submit']").is_disabled()
                assert page.locator("#ems-activate-reference").count() == 0
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
