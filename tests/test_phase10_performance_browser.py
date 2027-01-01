"""Phase 10 browser performance, visibility, overlap and cleanup regressions."""
from __future__ import annotations

import time

import pytest

from test_interactive_control_browser import (
    _open_control_workspace, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


def _set_visibility(page, state):
    page.evaluate(
        """state => {
          Object.defineProperty(document, 'visibilityState', {
            configurable: true, get: () => state,
          });
          document.dispatchEvent(new Event('visibilitychange'));
        }""", state)


def _requests_for(requests, fragment):
    return [item for item in requests if fragment in item["url"]]


def test_shared_refresh_scheduler_visibility_overlap_abort_and_backoff(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page()
            try:
                page.goto(service["url"])
                result = page.evaluate(
                    """async () => {
                      const mod = await import('/static/js/refresh-scheduler.js');
                      let visibility = 'visible';
                      Object.defineProperty(document, 'visibilityState', {
                        configurable: true, get: () => visibility,
                      });
                      let calls = 0, active = 0, maxActive = 0, aborted = 0;
                      let visibleStart = 0, visibleDone = 0;
                      const scheduler = mod.createRefreshScheduler({
                        intervalMs: 25,
                        refresh: async ({signal}) => {
                          calls += 1;
                          active += 1;
                          maxActive = Math.max(maxActive, active);
                          await new Promise((resolve, reject) => {
                            const timer = setTimeout(() => {
                              active -= 1;
                              resolve();
                            }, 70);
                            signal.addEventListener('abort', () => {
                              clearTimeout(timer);
                              active -= 1;
                              aborted += 1;
                              reject(new DOMException('Aborted', 'AbortError'));
                            }, {once: true});
                          });
                        },
                        shouldRun: () => true,
                        onVisibleStart: () => { visibleStart += 1; },
                        onVisibleDone: () => { visibleDone += 1; },
                      });
                      scheduler.start();
                      scheduler.trigger({force: true});
                      scheduler.trigger({force: true});
                      await new Promise(r => setTimeout(r, 160));
                      const callsBeforeHide = calls;
                      const maxBeforeHide = maxActive;
                      visibility = 'hidden';
                      document.dispatchEvent(new Event('visibilitychange'));
                      await new Promise(r => setTimeout(r, 160));
                      const callsHidden = calls;
                      const abortedAfterHide = aborted;
                      visibility = 'visible';
                      document.dispatchEvent(new Event('visibilitychange'));
                      await new Promise(r => setTimeout(r, 140));
                      const callsAfterVisible = calls;
                      const visibleStartCount = visibleStart;
                      const visibleDoneCount = visibleDone;
                      scheduler.destroy();
                      const callsBeforeDestroy = calls;
                      await new Promise(r => setTimeout(r, 120));
                      const callsAfterDestroy = calls;
                      const backoff0 = mod.backoffDelayMs(0);
                      const backoff10 = mod.backoffDelayMs(10);
                      return {
                        callsBeforeHide, maxBeforeHide, callsHidden,
                        abortedAfterHide, callsAfterVisible,
                        visibleStartCount, visibleDoneCount,
                        callsBeforeDestroy, callsAfterDestroy,
                        backoff0, backoff10,
                      };
                    }"""
                )
                assert result["maxBeforeHide"] == 1
                assert result["callsBeforeHide"] >= 2
                assert result["callsHidden"] == result["callsBeforeHide"]
                assert result["abortedAfterHide"] >= 1
                assert result["callsAfterVisible"] > result["callsHidden"]
                assert result["visibleStartCount"] >= 1
                assert result["visibleDoneCount"] >= 1
                assert result["callsAfterDestroy"] == result["callsBeforeDestroy"]
                assert 750 <= result["backoff0"] <= 1250
                assert 22500 <= result["backoff10"] <= 30000
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_shared_refresh_scheduler_trigger_waits_for_queued_forced_refresh(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page()
            try:
                page.goto(service["url"])
                result = page.evaluate(
                    """async () => {
                      const mod = await import('/static/js/refresh-scheduler.js');
                      let calls = 0;
                      const waitChecks = [];
                      const releases = [];
                      const notify = () => {
                        for (const check of waitChecks.splice(0)) check();
                      };
                      const waitCalls = n => new Promise(resolve => {
                        const check = () => {
                          if (calls >= n) resolve();
                          else waitChecks.push(check);
                        };
                        check();
                      });
                      const scheduler = mod.createRefreshScheduler({
                        intervalMs: 600000,
                        refresh: async () => {
                          calls += 1;
                          notify();
                          await new Promise(resolve => releases.push(resolve));
                        },
                        shouldRun: () => true,
                      });
                      const first = scheduler.trigger({force: true});
                      await waitCalls(1);
                      const second = scheduler.trigger({force: true});
                      let secondSettled = null;
                      second.then(value => { secondSettled = value; });
                      await new Promise(resolve => setTimeout(resolve, 20));
                      const duringFirst = secondSettled;
                      releases.shift()();
                      await first;
                      await waitCalls(2);
                      await new Promise(resolve => setTimeout(resolve, 20));
                      const duringSecond = secondSettled;
                      releases.shift()();
                      const secondResult = await second;
                      scheduler.destroy();
                      return {
                        calls, duringFirst, duringSecond, secondResult,
                      };
                    }"""
                )
                assert result["calls"] == 2
                assert result["duringFirst"] is None
                assert result["duringSecond"] is None
                assert result["secondResult"] is True
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_hidden_tab_pauses_polling_and_visible_tab_reconciles_immediately(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    service["runtime"].ems_controller_proxy = _FakeEmsProxy()
    requests = []
    errors = []
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            page.on("request", lambda request: requests.append({
                "url": request.url, "method": request.method,
                "at": time.monotonic(),
            }))
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                page.wait_for_timeout(400)
                requests.clear()
                _set_visibility(page, "hidden")
                page.wait_for_timeout(5600)
                assert not _requests_for(requests, "/control")
                assert not _requests_for(
                    requests, "/api/v1/ems-controller/status")

                requests.clear()
                before_visible = time.monotonic()
                reconciling_text = page.evaluate(
                    """() => {
                      Object.defineProperty(document, 'visibilityState', {
                        configurable: true, get: () => 'visible',
                      });
                      const started = performance.now();
                      document.dispatchEvent(new Event('visibilitychange'));
                      return {
                        elapsed: performance.now() - started,
                        reason: document.getElementById(
                          'control-apply-reason')?.textContent || '',
                      };
                    }"""
                )
                assert "Reconciling fresh control state" in reconciling_text["reason"]
                page.wait_for_timeout(350)
                control_requests = _requests_for(requests, "/control")
                assert control_requests, "visible reconciliation did not fetch"
                assert control_requests[0]["at"] - before_visible < 1.5
                assert _requests_for(
                    requests, "/api/v1/ems-controller/status")
                page.wait_for_function(
                    """() => !(
                      document.getElementById('control-apply-reason')
                        ?.textContent || ''
                    ).includes('Reconciling fresh control state')""",
                    timeout=5000)
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_ems_editing_keeps_live_safety_status_polling_and_drafts(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    service["runtime"].ems_controller_proxy = _FakeEmsProxy()
    requests = []
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1100, "height": 1000})
            page.on("request", lambda request: requests.append({
                "url": request.url, "method": request.method,
            }))
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                # Inactive panels are not initialized with configuration data.
                assert not any(
                    "/api/v1/ems-controller/configuration" in item["url"]
                    for item in requests)
                page.locator("#control-open").click()
                page.locator("#inverter-control-panel").wait_for(
                    state="visible", timeout=10000)
                page.locator("#control-details-diagnostics > summary").click()
                page.locator("#ems-execution-budget").wait_for(
                    state="visible", timeout=10000)
                page.locator("#unified-profile-edit-toggle").click()
                editor = page.locator("details[data-section='editor']")
                editor.wait_for(state="visible", timeout=5000)
                editor.locator("summary").click()
                field = page.locator("#ems-config-form input[name='blo_w']")
                field.fill("150")
                page.wait_for_timeout(300)
                requests.clear()
                page.wait_for_timeout(5600)
                assert any(
                    "/api/v1/ems-controller/status" in item["url"]
                    for item in requests)
                assert not any(
                    "/api/v1/ems-controller/configuration" in item["url"]
                    for item in requests)
                assert page.locator(
                    "#ems-config-form input[name='blo_w']").input_value() == "150"
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_interrupted_summary_communication_recovers_on_visibility(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    summary_requests = []

    def intercept(route):
        summary_requests.append(route.request.url)
        if len(summary_requests) == 1:
            route.abort("failed")
        else:
            route.continue_()

    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/control?view=summary", intercept)
            try:
                _open_control_workspace(page, service)
                # First periodic summary request is interrupted.
                page.wait_for_timeout(5600)
                assert len(summary_requests) == 1
                assert not errors, errors
                # Returning to visible forces immediate full reconciliation.
                _set_visibility(page, "hidden")
                page.wait_for_timeout(100)
                _set_visibility(page, "visible")
                page.wait_for_function(
                    """() => !(
                      document.getElementById('control-apply-reason')
                        ?.textContent || ''
                    ).includes('Reconciling fresh control state')""",
                    timeout=5000)
                page.wait_for_timeout(5600)
                assert len(summary_requests) >= 2
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_visibility_change_during_inflight_apply_does_not_duplicate_or_cancel(
        tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from test_interactive_control_browser import (
        _apply_control, _authorize_ui, _select_mode,
    )
    service = _start_control_service(tmp_path)
    manager = service["manager"]
    original = manager._fresh_frame_for_physical
    entered, release = __import__("threading").Event(), __import__("threading").Event()
    armed = {"value": False}

    def delayed(device):
        if armed["value"]:
            entered.set()
            assert release.wait(10)
        return original(device)

    monkeypatch.setattr(manager, "_fresh_frame_for_physical", delayed)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1100, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                posts = []
                page.on("request", lambda request: posts.append(request.url)
                        if request.method == "POST" and
                        request.url.endswith("/control/apply") else None)
                _select_mode(page, "3")
                armed["value"] = True
                _apply_control(page)
                assert entered.wait(5)
                # Hide during the in-flight command: polling stops, but the
                # command POST is not aborted or retried.
                _set_visibility(page, "hidden")
                page.wait_for_timeout(300)
                _set_visibility(page, "visible")
                page.wait_for_timeout(150)
                assert len(posts) == 1
                release.set()
                page.wait_for_function(
                    """() => /Operating mode Passive \\(3\\) applied and verified/.test(
                        document.getElementById('control-message')
                        ?.textContent || '')""",
                    timeout=15000)
                assert len(posts) == 1
                assert len(service["fake_client"].writes) == 1
                assert not errors, errors
            finally:
                release.set()
                page.close()
                browser.close()
    finally:
        release.set()
        service["stop"]()


def test_repeated_panel_open_close_stops_timers_and_multiple_tabs_isolated(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    service["runtime"].ems_controller_proxy = _FakeEmsProxy()
    page1_requests = []
    page2_requests = []
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1100, "height": 900})
            page1 = context.new_page()
            page2 = context.new_page()
            page1.on("request", lambda request: page1_requests.append(
                {"url": request.url, "method": request.method}))
            page2.on("request", lambda request: page2_requests.append(
                {"url": request.url, "method": request.method}))
            try:
                for page in (page1, page2):
                    _open_control_workspace(page, service)
                # Hide tab 1; tab 2 remains live and continues polling.
                _set_visibility(page1, "hidden")
                page1_requests.clear()
                page2_requests.clear()
                page1.wait_for_timeout(5500)
                assert not _requests_for(page1_requests, "/control")
                assert _requests_for(page2_requests, "/control")

                # Closing panels stops their periodic requests.
                page2.locator("#control-close").click()
                page2.wait_for_timeout(150)
                page2_requests.clear()
                page2.wait_for_timeout(5400)
                assert not _requests_for(page2_requests, "/control")
            finally:
                page1.close()
                page2.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
