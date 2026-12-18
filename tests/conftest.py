"""Shared offline CHINT fixtures for tests. No physical device is contacted."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ari_sofar.chint.comparison import COMPARISONS
from ari_sofar.chint.demo import build_demo
from ari_sofar.devices import load_settings

ROOT = Path(__file__).parents[1]


@pytest.fixture
def chint_demo(tmp_path):
    meter_db = tmp_path / "chint-meters.sqlite"
    inverter_db = tmp_path / "inverter.sqlite"
    demo = build_demo(ROOT, inverter_db, meter_db)
    settings = replace(load_settings(ROOT / "config.example.toml"),
                       database=str(inverter_db),
                       meter_database=str(meter_db))
    return SimpleNamespace(
        root=ROOT,
        meter_db=meter_db,
        inverter_db=inverter_db,
        settings=settings,
        catalogue=demo["catalogue"],
        registry=demo["registry"],
        ingest=demo["ingest"],
        home=demo["registry"].get("chint_home_synthetic"),
        lab=demo["registry"].get("chint_lab_synthetic"),
        mappings=COMPARISONS,
    )


@pytest.fixture(scope="session", autouse=True)
def _shared_playwright_browser():
    """Lazily reuse one Chromium browser per worker with isolated contexts.

    Playwright is started only when a browser test first calls
    ``sync_playwright()`` so non-browser tests keep their own clean asyncio
    loop state. Each test still gets fresh browser contexts/pages and closes
    them through its existing ``browser.close()`` call.
    """
    try:
        import playwright.sync_api as playwright_api
    except Exception:
        yield
        return

    import asyncio
    import asyncio.events as asyncio_events

    original = playwright_api.sync_playwright
    original_run_until_complete = asyncio.BaseEventLoop.run_until_complete
    state = {"manager": None, "tool": None, "browser": None, "loop": None}

    class _BrowserProxy:
        def __init__(self, browser):
            self._browser = browser
            self._contexts = []

        def new_context(self, **kwargs):
            context = self._browser.new_context(**kwargs)
            self._contexts.append(context)
            return context

        def new_page(self, **kwargs):
            return self.new_context(**kwargs).new_page()

        def close(self):
            for context in reversed(self._contexts):
                try:
                    context.close()
                except Exception:
                    pass
            self._contexts.clear()

    class _ChromiumProxy:
        def __init__(self, browser):
            self._browser = browser
            self._current = None

        def launch(self, **_kwargs):
            if self._current is not None:
                self._current.close()
            self._current = _BrowserProxy(self._browser)
            return self._current

    class _ToolProxy:
        def __init__(self, browser):
            self.chromium = _ChromiumProxy(browser)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            if self.chromium._current is not None:
                self.chromium._current.close()
            # Suspend Playwright's thread-local running-loop marker between
            # tests so non-browser asyncio.run()/service cleanup remains valid.
            try:
                asyncio_events._set_running_loop(None)
            except Exception:
                pass
            return False

    def _ensure_started():
        if state["browser"] is None:
            manager = original()
            tool = manager.start()
            browser = tool.chromium.launch()
            state.update(manager=manager, tool=tool, browser=browser,
                         loop=manager._loop)
        return state["browser"]

    def _shared():
        browser = _ensure_started()
        # Restore the suspended dispatcher loop marker for this browser call.
        try:
            asyncio_events._set_running_loop(state["loop"])
        except Exception:
            pass
        return _ToolProxy(browser)

    def _compatible_run_until_complete(loop, future):
        try:
            return original_run_until_complete(loop, future)
        except RuntimeError as exc:
            if "another loop is running" not in str(exc):
                raise
            running = asyncio_events._get_running_loop()
            asyncio_events._set_running_loop(None)
            try:
                return original_run_until_complete(loop, future)
            finally:
                asyncio_events._set_running_loop(running)

    asyncio.BaseEventLoop.run_until_complete = _compatible_run_until_complete
    playwright_api.sync_playwright = _shared
    try:
        yield
    finally:
        asyncio.BaseEventLoop.run_until_complete = original_run_until_complete
        playwright_api.sync_playwright = original
        if state["loop"] is not None:
            try:
                asyncio_events._set_running_loop(state["loop"])
            except Exception:
                pass
        if state["browser"] is not None:
            try:
                state["browser"].close()
            except Exception:
                pass
        if state["manager"] is not None:
            try:
                state["manager"].__exit__(None, None, None)
            except Exception:
                pass
        try:
            asyncio_events._set_running_loop(None)
        except Exception:
            pass
        import gc
        gc.collect()
