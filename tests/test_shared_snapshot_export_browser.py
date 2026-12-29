"""Focused Viewer dialog check for shared-snapshot export provenance/errors."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import threading

import pytest
from aiohttp import web

from ari_sofar.local_acquisition.client import SnapshotClientError
from ari_sofar.web import routes, snapshot_views
from ari_sofar.web.application import create_app
from nav_helpers import open_drawer
from test_raw_registers_shared_snapshot import _fresh_snapshot
from test_shared_snapshot_export import (
    _ring_sample, _shared_settings, _summary_sample,
)


def _shared_snapshot_service(tmp_path, monkeypatch):
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    snapshot = _fresh_snapshot(snapshot_dir)
    settings, database, catalogue, device = _shared_settings(tmp_path)
    state = {"error": False}

    async def fake_fetch(_device):
        return snapshot

    async def fake_history(device_, *, start=None, end=None, channels=None,
                           limit=1000, after=None, include_raw=False):
        if state["error"]:
            raise SnapshotClientError(
                "snapshot unavailable: synthetic offline",
                category="snapshot_unavailable")
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)
        if include_raw:
            samples = [_ring_sample(
                (end_dt - timedelta(seconds=30)).isoformat(),
                block_name="ac", raw_words=(301, 302))]
            resolution = "raw_ram"
        elif end_dt - start_dt > timedelta(seconds=900):
            samples = [_summary_sample(
                (end_dt - timedelta(minutes=4)).isoformat())]
            resolution = "minute"
        else:
            samples = [_ring_sample(
                (end_dt - timedelta(seconds=30)).isoformat())]
            resolution = "raw_ram"
        return {
            "samples": samples, "has_more": False, "next_after": None,
            "resolution": resolution,
            "history_source": ("summaries" if resolution == "minute"
                               else "raw_ram"),
            "retention": {"summary_retention_days": 7,
                          "hour_retention_days": 730,
                          "day_retention_days": 3650},
            "read_only": True, "physical_write_capability": False,
            "device_id": device_.id,
        }

    monkeypatch.setattr(snapshot_views, "fetch_snapshot_for_device", fake_fetch)
    monkeypatch.setattr(routes, "_fetch_local_history", fake_history)
    app = create_app(settings, {"inverter_home": catalogue}, database,
                     start_workers=False)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    result = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            result.update(
                runner=runner,
                port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    return f"http://127.0.0.1:{result['port']}/", state, stop


def test_export_dialog_surfaces_shared_snapshot_rows_and_unavailable_error(
        tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    url, state, stop = _shared_snapshot_service(tmp_path, monkeypatch)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                timezone_id="Europe/Vienna", accept_downloads=True)
            page = context.new_page()
            page_errors = []
            console_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("console", lambda message: console_errors.append(message.text)
                    if message.type == "error" and not message.text.startswith(
                        "Failed to load resource") else None)
            downloads = []
            page.on("download", lambda download: downloads.append(download))
            try:
                page.goto(url)
                page.locator("#device-select option").nth(0).wait_for(
                    state="attached", timeout=20000)
                page.locator("#footer-cycle").get_by_text(
                    "Received", exact=False).wait_for(timeout=20000)
                open_drawer(page, "export")
                form = page.locator("#export-form")
                form.wait_for()
                with page.expect_download(timeout=30000) as info:
                    form.locator("button[type=submit]").click()
                destination = tmp_path / "shared-export.csv"
                info.value.save_as(destination)
                lines = destination.read_text(encoding="utf-8").splitlines()
                assert len(lines) > 1
                header = lines[0].split(",")
                assert header[-2:] == ["source", "resolution"]
                text = destination.read_text(encoding="utf-8")
                assert "omarchy_summary" in text and "minute" in text
                assert "local_acquisition" in text and "raw_ram" in text
                status = page.locator("#export-status")
                status.get_by_text("record row", exact=False).wait_for(
                    timeout=10000)
                assert len(downloads) == 1

                state["error"] = True
                form.locator("button[type=submit]").click()
                status.get_by_text(
                    "Shared-snapshot history unavailable",
                    exact=False).wait_for(timeout=10000)
                assert "Export failed:" in status.inner_text()
                assert len(downloads) == 1
                assert not page_errors, page_errors
                assert not console_errors, console_errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        stop()
