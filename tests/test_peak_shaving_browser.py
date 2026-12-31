"""Browser acceptance for the compact Peak Shaving table UI (§9.29)."""
from __future__ import annotations

import json

import pytest

from test_interactive_control_browser import (
    _apply_control, _auth_scope_selected, _authorize_ui, _open_advanced,
    _open_auth_permissions, _open_control_workspace, _select_mode,
    _start_control_service,
)
from test_peak_shaving_control import (
    FakePeakModeClient, _enable_peak_class_b, _gateway_probe_with_peak,
    _seed_peak_thresholds,
)
from test_unbalanced_support_physical import _seed_energy_storage_mode


def _assert_no_page_overflow(page):
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= "
        "document.documentElement.clientWidth + 1") is True


def _assert_peak_geometry(page, peak):
    metrics = peak.evaluate("""el => {
      const r = el.getBoundingClientRect();
      const table = el.querySelector('.control-peak-table');
      const t = table ? table.getBoundingClientRect() : r;
      return {
        left: r.left, right: r.right,
        client: el.clientWidth, scroll: el.scrollWidth,
        tableLeft: t.left, tableRight: t.right,
        tableClient: table ? table.clientWidth : 0,
        tableScroll: table ? table.scrollWidth : 0,
        viewport: window.innerWidth,
      };
    }""")
    assert metrics["left"] >= 0
    assert metrics["right"] <= metrics["viewport"] + 1
    assert metrics["scroll"] <= metrics["client"] + 1
    assert metrics["tableLeft"] >= metrics["left"] - 1
    assert metrics["tableRight"] <= metrics["right"] + 1
    assert metrics["tableScroll"] <= metrics["tableClient"] + 1


def test_peak_shaving_compact_table_selection_validation_and_technical_details(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    # Persisted observed state: Passive mode 3 and original thresholds 0/0.
    _seed_energy_storage_mode(service["production"], service["home"].id, 3)
    _seed_peak_thresholds(service["production"], service["home"].id, 0, 0)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            writes = []
            page.on("request", lambda request: writes.append((
                request.method, request.url))
                if request.method != "GET" and (
                    "/control/propose" in request.url or
                    "/control/review" in request.url or
                    "/control/apply" in request.url or
                    "/control/restore" in request.url) else None)
            _open_control_workspace(page, service)
            # Presets remain absent.
            assert page.locator("#control-preset-card").count() == 0
            assert page.locator("#control-preset-activate").count() == 0
            assert page.locator("#control-preset-select").count() == 0
            _authorize_ui(page)
            page.wait_for_timeout(400)
            # In verified Passive mode the Passive schedule editor is visible.
            assert page.locator("#control-schedule-block").is_visible()
            assert page.locator("#control-peak-shaving-block").is_hidden()
            assert [item.get_attribute("value") for item in
                    page.locator("#control-mode-select option").all()] == [
                        "0", "3", "4"]

            # Selecting Peak Shaving only changes the draft/UI; no command
            # is transmitted and verified mode remains Passive (3).
            writes.clear()
            _select_mode(page, "4")
            page.wait_for_timeout(250)
            assert writes == []
            assert service["fake_client"].writes == []
            assert page.locator("#control-mode-actual").inner_text().strip() == "Passive (3)"
            assert page.locator("#control-schedule-block").is_hidden()
            assert page.locator("#control-schedule-body").is_hidden()
            peak = page.locator("#control-peak-shaving-block")
            assert peak.is_visible()

            # Compact three-column table matching Passive typography.
            headers = [item.inner_text().strip() for item in
                       peak.locator(".control-peak-table-head > [role=columnheader]").all()]
            assert headers == ["Parameter", "Verified", "Desired"]
            rows = peak.locator(".control-peak-row")
            assert rows.count() == 2
            assert [row.get_attribute("data-threshold") for row in rows.all()] == [
                "peak_shaving_threshold_1_w", "peak_shaving_threshold_2_w"]
            assert [item.inner_text().strip() for item in
                    peak.locator(".control-peak-setting").all()] == [
                        "Import limit", "Export limit"]
            assert [item.inner_text().strip() for item in
                    peak.locator(".control-peak-current").all()] == ["0 W", "0 W"]
            for input_box in peak.locator("input[type=number]").all():
                assert input_box.input_value() == "100"
                assert input_box.get_attribute("min") == "100"
                assert input_box.get_attribute("max") == "65535"
                assert input_box.get_attribute("step") == "1"
                assert input_box.get_attribute("aria-invalid") == "false"

            main_text = peak.inner_text()
            for expected in (
                    "Peak Shaving", "Parameter", "Verified", "Desired",
                    "Import limit", "Export limit", "0 W",
                    "Persistent configuration", "temporary experimental",
                    "operator approval", "restoration procedure",
                    "Not commissioned"):
                assert expected.lower() in main_text.lower(), expected
            # Main table is compact; engineering detail is not shown until the
            # Technical details disclosure is opened.
            for hidden_detail in (
                    "0x1130", "0x1132", "0xB30", "0x2B30", "NVM", "2021",
                    "V1.41", "V1.43", "restoration class",
                    "C_not_established", "unavailable_pending",
                    "high-word-first", "P4", "P5"):
                assert hidden_detail.lower() not in main_text.lower(), hidden_detail

            details = page.locator("#control-peak-technical")
            assert details.evaluate("e => e.open") is False
            assert page.locator("#control-peak-technical-body").is_visible() is False
            details.locator("summary").click()
            assert details.evaluate("e => e.open") is True
            body = page.locator("#control-peak-technical-body")
            assert body.is_visible()
            tech_text = body.inner_text()
            for expected in (
                    "0x1130/2", "0x1132/2", "0x1130/4", "0xB30", "0x2B30",
                    "high-word-first", "100..65535", "2021", "V1.41/V1.43",
                    "Restoration: C — exact restoration is not established",
                    "Import limit 0x1130/2", "Export limit 0x1132/2",
                    "local LCD editor", "0.1 kW", "100 W", "mode 4",
                    "verified Self-use"):
                assert expected.lower() in tech_text.lower(), expected
            full_peak_text = peak.inner_text()
            for forbidden in ("C_not_established_observed_original_outside_writable_range",
                              "unavailable_pending_operator_decision"):
                assert forbidden not in full_peak_text
            # Collapsing again keeps only the summary visible.
            details.locator("summary").click()
            assert details.evaluate("e => e.open") is False
            assert page.locator("#control-peak-technical-body").is_visible() is False

            # Threshold editing and inline validation: invalid input is flagged
            # in plain language; valid edits remain local and transmit nothing.
            first = page.locator("#control-peak-threshold-1-value")
            second = page.locator("#control-peak-threshold-2-value")
            first.fill("99")
            page.wait_for_function("""() => document.getElementById(
                'control-peak-threshold-1-value').getAttribute('aria-invalid') === 'true'""",
                timeout=5000)
            validation = page.locator("#control-peak-validation")
            assert validation.is_visible()
            assert "100 to 65535" in validation.inner_text()
            assert writes == [] and service["fake_client"].writes == []
            first.fill("1500")
            second.fill("2000")
            page.wait_for_function("""() => {
                const a = document.getElementById('control-peak-threshold-1-value');
                const b = document.getElementById('control-peak-threshold-2-value');
                const rows = document.querySelectorAll('.control-peak-row');
                return a.getAttribute('aria-invalid') === 'false' &&
                  b.getAttribute('aria-invalid') === 'false' &&
                  document.getElementById('control-peak-validation').hidden &&
                  rows[0]?.getAttribute('data-proposed') === '1500' &&
                  rows[1]?.getAttribute('data-proposed') === '2000';
            }""", timeout=5000)
            assert rows.nth(0).get_attribute("data-proposed") == "1500"
            assert rows.nth(1).get_attribute("data-proposed") == "2000"
            assert writes == [] and service["fake_client"].writes == []

            apply_button = page.locator("#control-apply-changes")
            assert apply_button.is_disabled()
            apply_title = (apply_button.get_attribute("title") or "").lower()
            assert "approved" in apply_title or "operator approval" in apply_title
            assert "pending" in apply_title
            status_text = page.locator("#control-apply-reason").inner_text().lower()
            assert "operator approval" in status_text
            assert "restoration" in status_text
            assert "0x1130" not in status_text and "c_not" not in status_text
            # Existing manual mode/AC/Passive/restore controls remain present.
            for selector in (
                    "#control-restore-finish", "#control-mode-segmented",
                    "#control-apply-changes", "#control-discard-changes",
                    "#control-remote-mode", "#control-remote-value",
                    "#control-bup-number"):
                assert page.locator(selector).count() == 1, selector

            # Selecting back to Passive shows the Passive editor again and
            # still transmits nothing.
            _select_mode(page, "3")
            page.wait_for_timeout(300)
            assert writes == []
            assert service["fake_client"].writes == []
            assert page.locator("#control-schedule-block").is_visible()
            assert peak.is_hidden()

            # Full-screen, half-screen (Emonio Viewer beside SOFAR) and narrow
            # layouts plus all three themes remain compact and overflow-free.
            _select_mode(page, "4")
            for theme in ("dark", "light", "instrument"):
                page.evaluate("""theme => {
                  for (let i = 0; i < 3 &&
                       document.documentElement.dataset.theme !== theme; i++)
                    document.getElementById('theme-toggle').click();
                }""", theme)
                assert page.evaluate("document.documentElement.dataset.theme") == theme
                for width, height in ((1440, 1024), (960, 1024), (720, 1024),
                                      (390, 844)):
                    page.set_viewport_size({"width": width, "height": height})
                    page.wait_for_timeout(120)
                    _assert_no_page_overflow(page)
                    _assert_peak_geometry(page, peak)
                    box = peak.bounding_box()
                    assert box and box["height"] < 260, (theme, width, box)
                    assert box["width"] > 250, (theme, width, box)
                    if width == 960 and theme == "dark":
                        details.locator("summary").click()
                        assert page.locator("#control-peak-technical-body").is_visible()
                        _assert_no_page_overflow(page)
                        _assert_peak_geometry(page, peak)
                        details.locator("summary").click()
            assert writes == [] and service["fake_client"].writes == []
            assert errors == []
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_peak_shaving_class_b_persistent_opt_in_and_retained_message_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_energy_storage_mode(service["production"], service["home"].id, 0)
    _seed_peak_thresholds(service["production"], service["home"].id, 0, 0)
    _enable_peak_class_b(service["manager"], "ARI-DEC-PEAK-20261222")
    service["manager"].gateway_command_capability_probe = (
        _gateway_probe_with_peak())
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1024, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            authorization_requests = []

            def capture_request(request):
                if request.method == "POST" and request.url.endswith(
                        "/control/authorization"):
                    try:
                        authorization_requests.append(request.post_data_json)
                    except Exception:
                        authorization_requests.append(None)
            page.on("request", capture_request)
            _open_control_workspace(page, service)
            page.locator("#control-authorize-open").click()
            page.locator("#control-auth-modal").wait_for(
                state="visible", timeout=5000)
            assert page.locator(
                "#control-authorization-card input[type=checkbox]").count() == 1
            assert page.locator(
                "#control-auth-advanced-permissions").evaluate(
                    "e => e.open") is False
            _open_auth_permissions(page)
            peak_wrap = page.locator("#control-auth-peak-shaving-wrap")
            assert peak_wrap.is_visible()
            peak_option = page.locator("#control-auth-peak-shaving")
            assert not _auth_scope_selected(page, "#control-auth-peak-shaving")
            assert "Persistent thresholds" in peak_wrap.inner_text()
            mode_wrap = page.locator("#control-auth-peak-shaving-mode-wrap")
            assert mode_wrap.is_visible()
            mode_option = page.locator("#control-auth-peak-shaving-mode")
            assert not _auth_scope_selected(
                page, "#control-auth-peak-shaving-mode")
            assert "Peak Shaving mode 4" in mode_wrap.inner_text()
            scope_text = page.locator("#control-auth-scope-summary").text_content()
            assert "Peak Shaving thresholds (persistent)" in scope_text
            assert "classification B accepted" in scope_text
            assert "Persistent NVM configuration" in scope_text
            page.locator("#control-authorize-ack").check()
            peak_option.click()
            mode_option.click()
            assert _auth_scope_selected(page, "#control-auth-peak-shaving")
            assert _auth_scope_selected(page, "#control-auth-peak-shaving-mode")
            assert "2 selected" in page.locator(
                "#control-auth-scope-count").inner_text()
            page.wait_for_function("""() => (document.getElementById(
                'control-authorize-ack-text')?.textContent || '').includes(
                'persistent NVM')""", timeout=5000)
            assert page.locator("#control-authorize-ack-text").inner_text().count(
                "persistent NVM") == 1
            page.locator("#control-auth-max-commands").fill("8")
            page.locator("#control-auth-duration").fill("20")
            page.locator("#control-authorize-start").click()
            page.wait_for_function("""() => document.getElementById(
                'control-status-badge')?.textContent?.trim() === 'Session active'""",
                timeout=20000)
            assert authorization_requests
            assert authorization_requests[-1]["peak_shaving_thresholds"] is True
            assert authorization_requests[-1]["peak_shaving_mode"] is True
            scope_after = page.locator(
                "#control-auth-scope-summary").text_content()
            assert "Peak Shaving 4" in scope_after
            assert "Peak Shaving mode opt-in" in scope_after
            page.wait_for_timeout(300)
            _select_mode(page, "4")
            peak = page.locator("#control-peak-shaving-block")
            main_text = peak.inner_text()
            assert "Import limit" in main_text and "Export limit" in main_text
            warning = page.locator("#control-peak-persistence-warning").inner_text()
            assert "Persistent configuration" in warning
            assert "temporary experimental" in warning
            assert "classification B" in warning
            assert "ARI-DEC-PEAK-20261222" in warning
            assert "retains these thresholds" in warning
            apply_button = page.locator("#control-apply-changes")
            assert apply_button.is_disabled()
            assert page.locator("#control-apply-reason").inner_text().strip()
            details = page.locator("#control-peak-technical")
            details.locator("summary").click()
            tech = page.locator("#control-peak-technical-body").inner_text()
            assert "Accepted classification B device decision" in tech
            assert "ARI-DEC-PEAK-20261222" in tech
            assert "Restoration: B" in tech
            assert "configured persistent thresholds retained" in tech
            assert "Import limit 0x1130/2" in tech
            assert "Export limit 0x1132/2" in tech
            assert service["fake_client"].writes == []
            assert errors == []
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_peak_shaving_mode4_requires_thresholds_and_acquisition_sync_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_energy_storage_mode(service["production"], service["home"].id, 0)
    _seed_peak_thresholds(service["production"], service["home"].id, 0, 0)
    _enable_peak_class_b(service["manager"], "ARI-DEC-PEAK-20261222")
    service["manager"].gateway_command_capability_probe = (
        _gateway_probe_with_peak())

    class _RunningWorker:
        @staticmethod
        def done():
            return False

    service["runtime"].workers[service["home"].id] = _RunningWorker()
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1024, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            acquisition_requests = []

            def acquisition_route(route):
                acquisition_requests.append(route.request.url)
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({
                                  "device_id": service["home"].id,
                                  "requested": True, "actual": "online",
                                  "error": None,
                                  "updated_at": "2099-01-01T00:00:00+00:00",
                                  "in_flight": 0,
                              }))
            page.route("**/api/v1/devices/inverter_home/acquisition",
                       acquisition_route)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            page.wait_for_timeout(300)
            _select_mode(page, "4")
            assert page.locator("#control-apply-changes").is_disabled()
            note = page.locator("#control-mode-availability")
            assert note.is_visible()
            assert note.inner_text().strip() == "Apply threshold settings first."
            assert "Apply threshold settings first." in (
                page.locator("#control-apply-changes").get_attribute("title") or "")
            assert "Apply threshold settings first." in page.locator(
                "#control-apply-reason").inner_text()
            # Returning to Passive clears the unconfigured Peak Shaving draft.
            _select_mode(page, "3")
            page.wait_for_timeout(150)
            assert page.locator("#control-apply-changes").is_enabled()
            assert page.locator("#control-mode-availability").is_hidden()

            # One-shot backend acquisition synchronization after a command
            # outcome clears a stale transient Paused display without polling.
            page.evaluate("""() => {
              document.getElementById('acquisition-state').textContent = 'Paused';
              const note = document.getElementById('acquisition-note');
              note.hidden = false;
              window.dispatchEvent(new CustomEvent('ari:control-command-completed', {
                detail: {deviceId: 'inverter_home', verified: false},
              }));
            }""")
            page.wait_for_function(
                "() => document.getElementById('acquisition-state')?.textContent === 'Online'",
                timeout=5000)
            assert page.locator("#acquisition-note").is_hidden()
            assert len(acquisition_requests) == 1
            page.wait_for_timeout(1300)
            assert len(acquisition_requests) == 1
            assert service["fake_client"].writes == []
            assert errors == []
            page.close()
            browser.close()
    finally:
        service["runtime"].workers.pop(service["home"].id, None)
        service["stop"]()


def test_passive_mode_precise_review_refusal_and_stale_peak_proposal_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_energy_storage_mode(service["production"], service["home"].id, 0)
    _seed_peak_thresholds(service["production"], service["home"].id, 200, 200)
    _enable_peak_class_b(service["manager"], "ARI-DEC-PEAK-20261222")
    service["manager"].gateway_command_capability_probe = (
        _gateway_probe_with_peak())
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1024, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            page.wait_for_timeout(300)
            # Reproduce the earlier session: a stale Peak Shaving threshold
            # proposal remains in the session under standard Passive auth
            # without a Peak Shaving opt-in scope.
            page.evaluate("""async () => {
              await fetch('/api/v1/ems/devices/inverter_home/control/propose', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({values: {peak_shaving_threshold_1_w: 100}}),
              });
              window.dispatchEvent(new CustomEvent('ari:measurement-cycle', {
                detail: {device_id: 'inverter_home'},
              }));
            }""")
            page.wait_for_timeout(400)

            # Switching to Passive and applying Mode must ignore/reset the
            # hidden threshold proposal and succeed as a single mode command.
            _select_mode(page, "3")
            _apply_control(page)
            page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=20000)
            assert service["fake_client"].writes == [(0x1110, [3])]
            state = page.evaluate("""async () => await (await fetch(
                '/api/v1/ems/devices/inverter_home/control')).json()""")
            assert state["session"]["current_verified_values"][
                "energy_storage_mode"] == 3
            assert state["session"]["proposed_values"][
                "peak_shaving_threshold_1_w"] == 200
            assert state["session"]["proposed_values"][
                "peak_shaving_threshold_2_w"] == 200
            assert state["session"]["last_review"]["executable"] is True

            # A genuine backend review refusal now displays the precise
            # non_executable_reasons text instead of the generic fallback.
            _select_mode(page, "4")
            _apply_control(page)
            page.wait_for_function("""() => /Command refused.*Mode 4/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=15000)
            message = page.locator("#control-message").inner_text()
            assert "mode 4 requires explicit allowed_values [0,3,4]" in message
            assert "prerequisites not met" not in message.lower()
            assert service["fake_client"].writes == [(0x1110, [3])]
            assert errors == []
            page.close()
            browser.close()
    finally:
        service["stop"]()


@pytest.mark.parametrize("replace_review", [False, True])
def test_peak_shaving_independent_threshold_edits_and_active_mode_message_browser(
        tmp_path, replace_review):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_energy_storage_mode(service["production"], service["home"].id, 0)
    _seed_peak_thresholds(service["production"], service["home"].id, 200, 200)
    _enable_peak_class_b(service["manager"], "ARI-DEC-PEAK-20261222")
    service["manager"].gateway_command_capability_probe = (
        _gateway_probe_with_peak())
    fake = FakePeakModeClient(200, 200)
    service["manager"].allow_peak_shaving_threshold_writes = True
    service["manager"].physical_client_factory = lambda _auth: fake
    service["fake_client"] = fake
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1024, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            _open_control_workspace(page, service)
            page.locator("#ems-manual-control-open").click()
            page.locator("#control-auth-modal").wait_for(
                state="visible", timeout=5000)
            _open_auth_permissions(page)
            page.locator("#control-authorize-ack").check()
            page.locator("#control-auth-peak-shaving").click()
            page.locator("#control-auth-peak-shaving-mode").click()
            assert _auth_scope_selected(page, "#control-auth-peak-shaving")
            assert _auth_scope_selected(page, "#control-auth-peak-shaving-mode")
            page.locator("#control-auth-max-commands").fill("12")
            page.locator("#control-auth-duration").fill("20")
            page.locator("#control-authorize-start").click()
            page.wait_for_function("""() => document.getElementById(
                'control-status-badge')?.textContent?.trim() === 'Session active'""",
                timeout=20000)
            page.wait_for_timeout(300)

            # Import-only edit in desired Peak Shaving (from verified Self-use):
            # leave the second input untouched; save thresholds then activate
            # mode 4 as two separately reviewed commands.
            _select_mode(page, "4")
            first = page.locator("#control-peak-threshold-1-value")
            second = page.locator("#control-peak-threshold-2-value")
            assert first.input_value() == "200"
            assert second.input_value() == "200"
            first.fill("100")
            page.wait_for_function(
                "() => !document.getElementById('control-apply-changes').disabled",
                timeout=5000)
            _apply_control(page, confirm=True)
            page.wait_for_function(
                "() => document.getElementById('control-pending-summary')"
                "?.textContent?.trim() === 'No pending changes'",
                timeout=20000)
            assert fake.writes == [
                (0x1130, [0, 100, 0, 200]), (0x1110, [4])]
            assert fake.registers[0x1130] == [0, 100, 0, 200]
            assert fake.registers[0x1110] == [4]
            assert "Peak Shaving" in page.locator("#control-message").inner_text()

            # Export-only edit later in the same session preserves Import 100 W;
            # active Peak Shaving updates sequence Self-use -> save -> mode 4.
            _select_mode(page, "4")
            assert first.input_value() == "100"
            assert second.input_value() == "200"
            second.fill("300")
            page.wait_for_function(
                "() => !document.getElementById('control-apply-changes').disabled",
                timeout=5000)
            _apply_control(page, confirm=True)
            page.wait_for_function(
                "() => /Peak Shaving verified/.test("
                "document.getElementById('control-message')?.textContent || '')",
                timeout=20000)
            assert fake.writes == [
                (0x1130, [0, 100, 0, 200]),
                (0x1110, [4]),
                (0x1110, [0]),
                (0x1130, [0, 100, 0, 300]),
                (0x1110, [4])]
            assert fake.registers[0x1130] == [0, 100, 0, 300]
            assert fake.registers[0x1110] == [4]

            button = page.locator("#control-apply-changes")
            assert button.is_disabled()
            assert first.is_enabled() and second.is_enabled()
            before = list(fake.writes)
            first.fill("110")
            page.wait_for_function(
                "() => !document.getElementById('control-apply-changes').disabled",
                timeout=5000)
            button.click()
            confirm = page.locator("#control-confirm-modal")
            confirm.wait_for(state="visible", timeout=5000)
            assert "Apply 3 supervised commands" in confirm.inner_text()
            assert "0x1130" in confirm.locator(
                "#control-confirm-technical").text_content()
            page.locator("#control-confirm-cancel").click()
            confirm.wait_for(state="hidden", timeout=5000)
            page.wait_for_timeout(200)
            assert fake.writes == before
            if replace_review:
                # A second tab reviews the proposal after our review and
                # before the threshold Apply reaches the command lock.
                def compete(route):
                    if fake.registers[0x1110] == [0]:
                        assert route.request.post_data_json["expected_review_id"]
                        response = page.request.post(
                            route.request.url.rsplit("/", 1)[0] + "/review",
                            data={})
                        assert response.json()["review"]["executable"]
                    route.continue_()
                page.route("**/control/apply", compete)
            button.click()
            confirm.wait_for(state="visible", timeout=5000)
            page.locator("#control-confirm-action").click()
            confirm.wait_for(state="hidden", timeout=5000)
            page.wait_for_function("""() => /Stopped at|Peak Shaving verified/.test(
                document.getElementById('control-message').textContent)""",
                timeout=20000)
            message = page.locator("#control-message").inner_text()
            if replace_review:
                assert "Stopped at 2/3" in message, message
                assert "review changed" in message
                assert fake.writes == before + [(0x1110, [0])]
                assert fake.registers[0x1130] == [0, 100, 0, 300]
                assert page.locator("#control-restore-finish").is_enabled()
                assert errors == []
                browser.close()
                return
            assert "Peak Shaving verified" in message, message
            assert fake.writes[len(before):] == [
                (0x1110, [0]), (0x1130, [0, 110, 0, 300]), (0x1110, [4])]
            assert button.is_disabled()
            assert "No changes to apply" in (
                page.locator("#control-apply-reason").inner_text() +
                (button.get_attribute("title") or ""))

            # Classification-B restoration returns to Self-use and retains the
            # configured thresholds; no second threshold write occurs.
            result = page.evaluate("""async () => {
              const headers = {'Content-Type': 'application/json'};
              const restored = await (await fetch(
                '/api/v1/ems/devices/inverter_home/control/restore',
                {method: 'POST', headers,
                 body: JSON.stringify({recovery_wait_s: 0})})).json();
              const ended = await (await fetch(
                '/api/v1/ems/devices/inverter_home/control/session/end',
                {method: 'POST', headers,
                 body: JSON.stringify({revoke_authorization: true})})).json();
              return {restored, ended};
            }""")
            restored = result["restored"]
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert [step["kind"] for step in
                    restored["restoration_steps"]] == ["operating_mode"]
            assert restored["persistent_thresholds_retained"] is True
            assert restored["original_threshold_values"] == {
                "peak_shaving_threshold_1_w": 200,
                "peak_shaving_threshold_2_w": 200}
            assert restored["retained_threshold_values"] == {
                "peak_shaving_threshold_1_w": 110,
                "peak_shaving_threshold_2_w": 300}
            assert result["ended"]["request_status"] == "success"
            assert fake.writes == [
                (0x1130, [0, 100, 0, 200]),
                (0x1110, [4]),
                (0x1110, [0]),
                (0x1130, [0, 100, 0, 300]),
                (0x1110, [4]),
                (0x1110, [0]),
                (0x1130, [0, 110, 0, 300]),
                (0x1110, [4]),
                (0x1110, [0])]
            assert not service["auth_path"].exists()
            assert errors == []
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_peak_shaving_controls_remain_available_on_labor_and_device_switch(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    lab = service["lab"].id
    _seed_energy_storage_mode(service["production"], lab, 4)
    _seed_peak_thresholds(service["production"], lab, 200, 300)
    _seed_energy_storage_mode(service["production"], service["home"].id, 0)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 980, "height": 940})
            writes = []
            page.on("request", lambda req: writes.append(req.url)
                    if req.method == "POST" and "/control/" in req.url else None)
            _open_control_workspace(page, service)
            page.locator("#device-select").select_option(lab)
            page.wait_for_function("""() => document.querySelector(
                '#control-mode-actual').textContent === 'Peak Shaving (4)'""",
                timeout=15000)
            desc = page.locator("#control-mode-description")
            assert "Mode selection alone never transmits" in desc.inner_text()
            assert "LCD control only" not in page.locator(
                "#control-mode-availability").inner_text()
            peak = page.locator("#control-peak-shaving-block")
            assert peak.is_visible()
            assert page.locator("#control-schedule-block").is_hidden()
            assert page.locator("#control-mode-segment-4").is_enabled()
            assert page.locator("#control-apply-changes").is_disabled()
            first = page.locator("#control-peak-threshold-1-value")
            second = page.locator("#control-peak-threshold-2-value")
            assert first.is_visible()
            assert second.is_visible()
            assert first.input_value() == "200"
            assert second.input_value() == "300"
            _assert_no_page_overflow(page)
            page.locator("#device-select").select_option(service["home"].id)
            page.wait_for_function("""() => document.querySelector(
                '#control-mode-actual').textContent === 'Self-use (0)'""",
                timeout=15000)
            assert page.locator("#control-mode-segment-4").is_enabled()
            assert page.locator("#control-peak-shaving-block").is_hidden()
            assert not writes
            browser.close()
    finally:
        service["stop"]()
