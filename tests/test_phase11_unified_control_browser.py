"""Phase 11 unified Control workspace browser acceptance.

Synthetic temp database, loopback owner fixture and fake controller proxy only;
no real device, gateway, production database or service is accessed.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from test_interactive_control_browser import (
    _open_control_workspace, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


SCREENSHOT_DIR = Path(os.environ.get(
    "PHASE11_SCREENSHOT_DIR", "/tmp/opencode/phase11-screenshots"))


def _screenshot(page, name, *, full_page=True):
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOT_DIR / name), full_page=full_page)


def _set_visibility(page, state):
    page.evaluate(
        """state => {
          Object.defineProperty(document, 'visibilityState', {
            configurable: true, get: () => state,
          });
          document.dispatchEvent(new Event('visibilitychange'));
        }""", state)


def _customs_requests(requests):
    return [
        item for item in requests
        if ("/api/v1/ems/devices/inverter_home/control" in item["url"] or
            "/api/v1/ems-controller/status" in item["url"] or
            "/api/v1/ems-controller/control" in item["url"])
    ]


def test_unified_control_profile_apply_profiles_restore_and_live_editing(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    live = {"battery_power_w": 120}
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)

            def intercept_manual_control(route):
                if route.request.method != "GET":
                    route.continue_()
                    return
                response = route.fetch()
                data = response.json()
                manual = data.get("manual_research")
                if isinstance(manual, dict) and isinstance(manual.get("live"), dict):
                    values = manual["live"].setdefault("values", {})
                    values["battery_power_w"] = live["battery_power_w"]
                route.fulfill(response=response, json=data)

            page.route(
                "**/api/v1/ems/devices/inverter_home/control*",
                intercept_manual_control)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                assert page.locator("#unified-ownership").inner_text().strip() == "EMS"
                assert page.locator(
                    "#unified-ems-regulation").inner_text().strip() == "Active"
                assert "Active regulation" in page.locator(
                    "#unified-operation").inner_text()
                applied = page.locator("#unified-applied").inner_text()
                assert "Passive (3)" in applied and "Grid power target 0 W" in applied
                assert "Battery minimum 100 W" in applied
                assert "Maximum battery charging power 400 W" in applied
                assert page.locator("#unified-pending").inner_text().strip() == "None"
                assert not page.locator(
                    "#control-details-diagnostics").evaluate("e => e.open")
                assert "Maximum battery charging power 0 W" in page.locator(
                    "#unified-restoration").text_content()
                page.wait_for_function(
                    "() => (document.getElementById('unified-live-battery_power_w')"
                    "?.textContent || '').includes('120')", timeout=10000)

                # One visible Control entry; no duplicate separate EMS panel.
                nav = page.locator(".utility-controls > button").evaluate_all(
                    """nodes => nodes.filter(n => n.getClientRects().length > 0)
                        .map(n => n.id || (n.getAttribute('popovertarget') ??
                          n.dataset.open ?? n.textContent.trim()))""")
                assert nav == [
                    "control-open", "console-monitoring", "system-log-open",
                    "console-tools", "settings", "theme-toggle"], nav
                assert page.locator("#ems-controller-open").is_hidden()
                assert page.locator(
                    "#inverter-control-panel #ems-controller-panel").count() == 1
                assert page.locator("main > #ems-controller-panel").count() == 0

                # Technical/diagnostic detail remains collapsed by default.
                for selector in (
                        "details[data-section='acquisition']",
                        "details[data-section='technical']",
                        "details[data-section='editor']",
                        "details[data-section='events']"):
                    details = page.locator(selector)
                    assert details.count() == 1, selector
                    assert not details.evaluate("node => node.open"), selector
                assert not page.locator("#control-advanced").evaluate(
                    "node => node.open")

                # Operator-first: profile editor is hidden until Edit profile is clicked.
                assert page.locator("#unified-profile-editor").is_hidden()
                page.locator("#unified-profile-edit-toggle").click()
                page.locator("#unified-profile-editor").wait_for(
                    state="visible", timeout=5000)
                # Automatic profile editor fixed fields, bounds and draft.
                assert page.locator("#unified-profile-mode").is_disabled()
                assert page.locator("#unified-profile-mode").input_value() == "3"
                assert page.locator("#unified-profile-timeout").input_value() == "0"
                assert page.locator("#unified-profile-action").input_value() == "0"
                assert page.locator("#unified-profile-gdes").get_attribute(
                    "min") == "-500"
                assert page.locator("#unified-profile-gdes").get_attribute(
                    "max") == "400"
                assert page.locator("#unified-profile-blo").get_attribute(
                    "min") == "-200"
                assert page.locator("#unified-profile-blo").get_attribute(
                    "max") == "400"
                assert page.locator("#unified-profile-bup").get_attribute(
                    "min") == "0"
                assert page.locator("#unified-profile-bup").get_attribute(
                    "max") == "400"
                assert page.locator("#unified-profile-gdes").input_value() == "0"
                assert page.locator("#unified-profile-blo").input_value() == "100"
                assert page.locator("#unified-profile-bup").input_value() == "400"

                page.locator("#unified-profile-blo").fill("150")
                page.wait_for_function(
                    "() => (document.getElementById('unified-pending')"
                    "?.textContent || '').includes('Battery minimum 100 W → 150 W')",
                    timeout=5000)
                assert "Pending draft" in page.locator(
                    "#unified-profile-draft-summary").inner_text()

                # Live measurements keep updating while the draft stays intact.
                live["battery_power_w"] = 234
                page.evaluate(
                    """id => window.dispatchEvent(new CustomEvent(
                        'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function(
                    "() => (document.getElementById('unified-live-battery_power_w')"
                    "?.textContent || '').includes('234')", timeout=10000)
                assert page.locator("#unified-profile-blo").input_value() == "150"
                assert "Battery minimum 100 W → 150 W" in page.locator(
                    "#unified-pending").inner_text()
                _screenshot(page, "unified-workspace-automatic.png")

                # Review -> modal -> explicit confirm with digest.
                page.locator("#unified-profile-review").click()
                modal = page.locator("#unified-profile-apply-modal")
                modal.wait_for(state="visible", timeout=10000)
                assert proxy.execution.calls[-1][0] == "preview-profile"
                preview_request = proxy.execution.calls[-1][1]
                assert preview_request["expected_active"]["blo_w"] == 100
                assert preview_request["profile"]["blo_w"] == 150
                assert not any(call[0] == "apply-profile"
                               for call in proxy.execution.calls)
                modal_body = page.locator(
                    "#unified-profile-apply-body").inner_text()
                body_lower = modal_body.lower()
                for expected in (
                    "operating mode", "grid power target", "battery minimum",
                    "maximum battery charging power", "command timeout",
                    "timeout action", "100 w", "150 w",
                    "1 change-only schedule write",
                    "no manual takeover required",
                    "no operating mode change required",
                    "no intermediate restore required",
                    "automatic regulation continues",
                    "restoration obligation preserved",
                    "self-use (0) · grid power target 0 w · battery minimum 0 w · "
                    "maximum battery charging power 0 w"):
                    assert expected in body_lower, expected
                assert "gdes 0 w" not in body_lower
                assert "blo 0 w" not in body_lower
                assert "bup 0 w" not in body_lower
                confirm = page.locator("#unified-profile-apply-confirm")
                assert confirm.is_enabled()
                _screenshot(page, "unified-profile-review-modal.png",
                            full_page=False)
                confirm.click()
                modal.wait_for(state="hidden", timeout=10000)
                page.wait_for_function(
                    "() => (document.getElementById('unified-applied')"
                    "?.textContent || '').includes('Battery minimum 150 W')",
                    timeout=15000)
                page.wait_for_function(
                    "() => (document.getElementById('unified-pending')"
                    "?.textContent || '').trim() === 'None'", timeout=10000)
                feedback = page.locator("#unified-feedback").inner_text()
                assert "applied" in feedback.lower()
                assert "change-only" in feedback.lower()
                apply_calls = [call for call in proxy.execution.calls
                               if call[0] == "apply-profile"]
                assert len(apply_calls) == 1
                apply_payload = apply_calls[0][1]
                assert apply_payload["confirm"] is True
                assert isinstance(apply_payload["preview_digest"], str)
                assert len(apply_payload["preview_digest"]) >= 32
                assert apply_payload["profile"]["blo_w"] == 150
                assert apply_payload["expected_active"]["blo_w"] == 100
                assert proxy.execution.active_profile["blo_w"] == 150
                assert proxy.execution.desired["blo_w"] == 150
                assert not any(call[0] in (
                    "manual-control", "start", "stop-restore")
                    for call in proxy.execution.calls)
                manual_state = service["manager"].state(service["home"].id)
                assert manual_state["session"] is None
                assert service["fake_client"].writes == []

                # Save a named profile: never activates or writes.
                execution_calls_before = len(proxy.execution.calls)
                page.locator("#unified-profile-gdes").fill("0")
                page.locator("#unified-profile-blo").fill("120")
                page.locator("#unified-profile-bup").fill("350")
                page.locator("#unified-profile-name").fill("evening")
                page.locator("#unified-profile-label").fill("Evening plan")
                page.locator("#unified-profile-save").click()
                page.wait_for_function(
                    "() => /saved/i.test(document.getElementById('unified-feedback')"
                    "?.textContent || '')", timeout=10000)
                assert proxy.profile_calls[-1][0] == "save_profile"
                saved = proxy.profile_calls[-1][1]
                assert saved["name"] == "evening"
                assert saved["label"] == "Evening plan"
                assert saved["desired"] == {
                    "mode": 3, "gdes_w": 0, "blo_w": 120, "bup_w": 350,
                    "timeout_s": 0, "timeout_action": 0,
                }
                assert proxy.execution.active_profile["blo_w"] == 150
                assert proxy.execution.desired["blo_w"] == 150
                assert len(proxy.execution.calls) == execution_calls_before
                assert "no activation" in page.locator(
                    "#unified-feedback").inner_text().lower()
                page.wait_for_function(
                    "() => [...document.querySelectorAll("
                    "'#unified-profile-select option')].some("
                    "o => o.value === 'evening')", timeout=10000)

                # Reset draft to applied, then load named profile into draft.
                page.locator("#unified-profile-reset").click()
                page.wait_for_function(
                    "() => (document.getElementById('unified-pending')"
                    "?.textContent || '').trim() === 'None'", timeout=5000)
                assert page.locator("#unified-profile-blo").input_value() == "150"
                page.locator("#unified-profile-select").select_option("evening")
                page.locator("#unified-profile-load").click()
                page.wait_for_function(
                    "() => document.getElementById('unified-profile-blo')"
                    "?.value === '120'", timeout=5000)
                assert page.locator("#unified-profile-bup").input_value() == "350"
                pending_text = page.locator("#unified-pending").inner_text()
                assert "Battery minimum 150 W → 120 W" in pending_text
                assert "Maximum battery charging power 400 W → 350 W" in pending_text
                assert "Loaded named profile evening" in page.locator(
                    "#unified-feedback").inner_text()
                assert proxy.execution.active_profile["blo_w"] == 150
                assert len(proxy.execution.calls) == execution_calls_before

                # Delete named profile never activates or writes.
                page.locator("#unified-profile-delete").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                assert "Delete named EMS profile" in confirm.inner_text()
                assert not any(call[0] == "delete_profile"
                               for call in proxy.profile_calls)
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => [...document.querySelectorAll("
                    "'#unified-profile-select option')].every("
                    "o => o.value !== 'evening')", timeout=10000)
                assert proxy.profile_calls[-1][0] == "delete_profile"
                assert proxy.profile_calls[-1][1] == "evening"
                assert len(proxy.execution.calls) == execution_calls_before
                assert proxy.execution.active_profile["blo_w"] == 150

                # Stop & Restore preview modal shows the exact destination
                # settings and ordered steps before explicit confirmation.
                page.locator("#ems-stop-restore").click()
                restore_modal = page.locator("#unified-stop-restore-modal")
                restore_modal.wait_for(state="visible", timeout=5000)
                restore_text = page.locator(
                    "#unified-stop-restore-body").inner_text()
                restore_lower = restore_text.lower()
                for expected in (
                    "restoration destination", "operating mode",
                    "grid power target", "battery minimum",
                    "maximum battery charging power", "command timeout",
                    "timeout action", "0 w", "no automatic retry",
                    "restoration snapshot"):
                    assert expected in restore_lower, expected
                assert "gdes" not in restore_lower
                assert "blo" not in restore_lower
                assert "bup" not in restore_lower
                technical = page.locator("#unified-stop-restore-technical")
                assert technical.count() == 1
                assert not technical.evaluate("node => node.open")
                technical.locator("summary").click()
                restore_technical = technical.inner_text().lower()
                for expected in (
                    "gdes_w=", "blo_w=", "bup_w=", "0x1187", "0x1110",
                    "passive_schedule", "operating_mode",
                    "synthetic-original-digest"):
                    assert expected in restore_technical, expected
                restore_confirm = page.locator("#unified-stop-restore-confirm")
                assert restore_confirm.is_enabled()
                _screenshot(page, "unified-stop-restore-modal.png",
                            full_page=False)
                restore_confirm.click()
                restore_modal.wait_for(state="hidden", timeout=10000)
                page.wait_for_function(
                    "() => /EMS regulation ended — Local control active/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=10000)
                assert "original settings restored" in page.locator(
                    "#unified-feedback").inner_text()
                assert page.locator("#unified-ownership").inner_text().strip() == (
                    "Local")
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")
                assert proxy.execution.calls[-1][0] == "stop-restore"
                assert proxy.execution.state == "monitoring"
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


def test_unified_control_ownership_states_responsive_themes_and_polling(
        tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    from types import SimpleNamespace as NS
    from ari_sofar.control import interactive
    from ari_sofar.control.shared_frame import manual_guard as real_manual_guard

    def shared_guard(runtime, device):
        return real_manual_guard(
            NS(ems_controller_proxy=runtime.ems_controller_proxy),
            NS(id=device.id, transport="shared_snapshot"))

    monkeypatch.setattr(interactive, "manual_guard", shared_guard)
    requests = []
    errors = []
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            page.on("request", lambda request: requests.append({
                "url": request.url, "method": request.method,
            }))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                assert page.locator("#unified-ownership").inner_text().strip() == "EMS"
                assert page.locator(
                    "#unified-ems-regulation").inner_text().strip() == "Active"

                # Responsive and theme geometry of the unified workspace.
                for theme in ("dark", "light", "instrument"):
                    page.evaluate("""theme => {
                      for (let i = 0; i < 4 &&
                           document.documentElement.dataset.theme !== theme; i++)
                        document.getElementById('theme-toggle').click();
                    }""", theme)
                    assert page.evaluate(
                        "document.documentElement.dataset.theme") == theme
                    for width, height in ((1440, 1024), (960, 1024), (720, 960)):
                        page.set_viewport_size({"width": width, "height": height})
                        page.wait_for_timeout(120)
                        geometry = page.evaluate("""() => {
                          const panel = document.getElementById(
                            'inverter-control-panel');
                          const overview = document.getElementById(
                            'control-unified-overview');
                          const profile = document.getElementById(
                            'unified-profile-editor');
                          const rect = node => node.getBoundingClientRect();
                          return {
                            pageOverflow: document.documentElement.scrollWidth -
                              document.documentElement.clientWidth,
                            panelOverflow: panel.scrollWidth - panel.clientWidth,
                            overviewOverflow: overview.scrollWidth -
                              overview.clientWidth,
                            profileVisible: profile.getBoundingClientRect()
                              .height > 0,
                            overviewVisible: rect(overview).height > 0,
                          };
                        }""")
                        assert geometry["pageOverflow"] <= 1, (
                            theme, width, geometry)
                        assert geometry["panelOverflow"] <= 1, (
                            theme, width, geometry)
                        assert geometry["overviewOverflow"] <= 1, (
                            theme, width, geometry)
                        assert not geometry["profileVisible"], (theme, width, geometry)
                        assert geometry["overviewVisible"], (theme, width)
                        page.locator("#unified-profile-edit-toggle").click()
                        page.locator("#unified-profile-editor").wait_for(
                            state="visible", timeout=5000)
                        profile_geometry = page.evaluate("""() => {
                          const panel = document.getElementById(
                            'inverter-control-panel');
                          const profile = document.getElementById(
                            'unified-profile-editor');
                          const r = profile.getBoundingClientRect();
                          const p = panel.getBoundingClientRect();
                          return {visible: r.height > 0,
                            within: r.right <= p.right + 1 && r.left >= p.left - 1,
                            overflow: profile.scrollWidth - profile.clientWidth};
                        }""")
                        assert profile_geometry["visible"], (theme, width, profile_geometry)
                        assert profile_geometry["within"], (theme, width, profile_geometry)
                        assert profile_geometry["overflow"] <= 1, (theme, width, profile_geometry)
                        page.locator("#unified-profile-edit-toggle").click()
                        page.locator("#unified-profile-editor").wait_for(
                            state="hidden", timeout=5000)
                _screenshot(page, "unified-workspace-responsive-light.png")
                page.set_viewport_size({"width": 1440, "height": 1024})
                page.evaluate("""() => {
                  for (let i = 0; i < 4 &&
                       document.documentElement.dataset.theme !== 'dark'; i++)
                    document.getElementById('theme-toggle').click();
                }""")

                # Manual ownership state after coordinated manual-control action.
                page.locator("#ems-manual-control-open").click()
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'manual'", timeout=15000)
                assert page.locator("#unified-ownership").inner_text().strip() == (
                    "Manual")
                assert "Authorization" in page.locator(
                    "#unified-operation").inner_text()
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")
                assert proxy.execution.state == "manual_ownership"
                assert "manual" in page.locator(
                    "#unified-operation").inner_text().lower() or "authorization" in (
                    page.locator("#unified-operation").inner_text().lower())
                page.wait_for_timeout(300)

                # No ownership held and no restoration obligation: Local
                # control / EMS not regulating.
                proxy.execution.state = "monitoring"
                proxy.execution.restoration_required = False
                page.evaluate("""() => window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'))""")
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'locked'", timeout=15000)
                page.wait_for_timeout(300)
                page.wait_for_function(
                    "() => { const e = document.getElementById('unified-ownership');"
                    " return e?.dataset.ownership === 'locked' &&"
                    " /Local/.test(e.textContent || ''); }", timeout=15000)
                locked_text = page.locator("#unified-ownership").inner_text()
                assert "Local" in locked_text
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")
                assert "Monitoring" in page.locator(
                    "#unified-ems-regulation-detail").inner_text()
                _screenshot(page, "unified-workspace-ownership-locked.png")

                # Hidden and closed workspaces make zero polling requests.
                requests.clear()
                _set_visibility(page, "hidden")
                page.wait_for_timeout(5600)
                assert not _customs_requests(requests), requests
                _set_visibility(page, "visible")
                page.wait_for_timeout(350)
                assert _customs_requests(requests), requests
                if page.locator("#control-auth-modal").is_visible():
                    page.locator("#control-auth-close").click()
                    page.locator("#control-auth-modal").wait_for(
                        state="hidden", timeout=5000)
                page.locator("#control-close").click()
                page.wait_for_timeout(250)
                requests.clear()
                page.wait_for_timeout(5200)
                assert not _customs_requests(requests), requests
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_unified_workspace_real_controller_proxy_applies_active_profile(
        tmp_path):
    """End-to-end synthetic acceptance: unified UI -> Viewer proxy -> real
    controller execution -> synthetic gateway, with no manual takeover."""
    from ari_sofar.ems_controller.api import StatusApi
    from ari_sofar.web.ems_controller import (
        EmsControllerProxy, EmsControllerViewConfig,
    )
    from test_phase11_unified_control import _rolling_controller
    from ari_sofar.ems_controller.execution import encode_schedule

    playwright = pytest.importorskip("playwright.sync_api")
    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    controller, gateway, ownership, clock = _rolling_controller(controller_dir)
    api = StatusApi(controller.config.api, controller).start()
    viewer_dir = tmp_path / "viewer"
    viewer_dir.mkdir()
    service = _start_control_service(viewer_dir, with_template=True)
    service["runtime"].ems_controller_proxy = EmsControllerProxy(
        EmsControllerViewConfig(
            enabled=True, address="127.0.0.1", port=api.port,
            status_token_file=str(controller_dir / "api.token"),
            config_token_file=str(controller_dir / "configuration.token")))
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_path = controller_dir / "state" / "original-snapshot.json"
        original_bytes = original_path.read_bytes()
        assert len(gateway.write_attempts) == 2
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                assert "Battery minimum 100 W" in page.locator(
                    "#unified-applied").inner_text()
                page.locator("#unified-profile-edit-toggle").click()
                page.locator("#unified-profile-editor").wait_for(
                    state="visible", timeout=5000)
                page.locator("#unified-profile-blo").fill("150")
                page.wait_for_function(
                    "() => (document.getElementById('unified-pending')"
                    "?.textContent || '').includes('Battery minimum 100 W → 150 W')",
                    timeout=5000)
                page.locator("#unified-profile-review").click()
                modal = page.locator("#unified-profile-apply-modal")
                modal.wait_for(state="visible", timeout=10000)
                page.locator("#unified-profile-apply-confirm").click()
                modal.wait_for(state="hidden", timeout=10000)
                page.wait_for_function(
                    "() => (document.getElementById('unified-applied')"
                    "?.textContent || '').includes('Battery minimum 150 W')",
                    timeout=15000)
                assert gateway.write_attempts[:2] == [
                    (0x1110, [3]),
                    (0x1187, encode_schedule({
                        "gdes_w": 0, "blo_w": 100, "bup_w": 400})),
                ]
                assert gateway.write_attempts[2:] == [
                    (0x1187, encode_schedule({
                        "gdes_w": 0, "blo_w": 150, "bup_w": 400}))]
                status = controller.execution_status()
                assert status["state"] == "active_regulation"
                assert status["active_profile"]["blo_w"] == 150
                assert status["desired"]["blo_w"] == 150
                assert status["restoration_required"] is True
                assert original_path.read_bytes() == original_bytes
                assert service["fake_client"].writes == []
                assert service["manager"].state(
                    service["home"].id)["session"] is None
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
        api.stop()
        controller.close()
