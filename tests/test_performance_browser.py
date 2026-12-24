"""Browser acceptance for the v0.7.7 performance changes."""
import pytest

from test_browser import browser_service  # noqa: F401


def test_animated_bars_keep_signed_geometry_with_transform_scaling(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        result = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/synthetic_a/latest')).json();
          const set = (name, value) => {
            const item = snapshot.measurements.find(m => m.name === name);
            if (item) item.value = value;
          };
          set('inverter_active_power_l1', -120);
          set('inverter_active_power_l2', 120);
          measurements.renderMeasurements(snapshot, {id: 'synthetic_a'},
                                          {fresh: true});
          await new Promise(resolve => setTimeout(resolve, 800));
          const geometry = name => {
            const cell = document.querySelector(`td[data-channel=${name}]`).getBoundingClientRect();
            const level = (suffix) => {
              const part = document.querySelector(
                `td[data-channel=${name}] .meter-level.${suffix}`);
              const rect = part.getBoundingClientRect();
              return {left: rect.left, right: rect.right, width: rect.width,
                      transform: getComputedStyle(part).transform};
            };
            return {center: cell.left + cell.width / 2,
                    positive: level('pos'), negative: level('neg')};
          };
          return {negative: geometry('inverter_active_power_l1'),
                  positive: geometry('inverter_active_power_l2')};
        }""")
        negative = result["negative"]
        assert negative["negative"]["width"] > 0
        assert negative["negative"]["right"] <= negative["center"] + 1
        assert negative["positive"]["width"] < 0.5
        positive = result["positive"]
        assert positive["positive"]["width"] > 0
        assert positive["positive"]["left"] >= positive["center"] - 1
        assert positive["negative"]["width"] < 0.5
        for side in (negative, positive):
            assert side["positive"]["transform"] != "none"
            assert side["negative"]["transform"] != "none"
        page.close()
        browser.close()


def test_collapsed_history_does_not_fetch_series(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        page.locator("[data-workspace-toggle=history]").click()
        page.wait_for_timeout(500)
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.wait_for_timeout(6000)
        assert not any("/history/series" in url for url in requests)
        # Live measurements and the panel summary still update.
        assert page.locator('[data-panel-summary="history"]').is_visible()
        page.locator("[data-workspace-toggle=history]").click()
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        page.close()
        browser.close()


def test_background_tab_suppresses_dashboard_requests(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        page.wait_for_timeout(400)
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.evaluate("""() => {
          window.__benchVisibility = 'hidden';
          Object.defineProperty(document, 'visibilityState', {
            configurable: true,
            get: () => window.__benchVisibility || 'visible',
          });
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        assert page.evaluate("document.visibilityState") == "hidden"
        page.wait_for_timeout(6000)
        api_requests = [url for url in requests if "/api/" in url]
        assert api_requests == [], api_requests
        page.evaluate("""() => {
          window.__benchVisibility = 'visible';
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_timeout(1500)
        assert any("/latest" in url for url in requests), requests
        assert page.locator("#history-plot circle").count() >= 8
        page.close()
        browser.close()
