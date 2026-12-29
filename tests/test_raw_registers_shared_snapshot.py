"""Focused regression for Raw registers on shared_snapshot Viewer devices.

Synthetic snapshot fixture only; no production service, database, device or
network endpoint is accessed.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import CommunicationInterface, Device, Settings
from ari_sofar.storage import Store
from ari_sofar.web import snapshot_views
from ari_sofar.web.application import create_app

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner,
)


def _fresh_snapshot(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        snapshot = deepcopy(owner.run_cycle())
    finally:
        owner.close()
    now = datetime.now(timezone.utc)
    snapshot["generated_at"] = now.isoformat()
    snapshot["cycle_started_at"] = (now - timedelta(seconds=1)).isoformat()
    snapshot["cycle_completed_at"] = now.isoformat()
    for block in snapshot["blocks"].values():
        if isinstance(block, dict) and block.get("outcome") == "success":
            block["request_started_at"] = (
                now - timedelta(seconds=1)).isoformat()
            block["response_received_at"] = now.isoformat()
            block["fresh"] = True
    return snapshot


def test_shared_snapshot_raw_route_serves_latest_block_without_404(
        tmp_path, monkeypatch):
    snapshot = _fresh_snapshot(tmp_path)
    token = tmp_path / "api.token"
    token.write_text("synthetic-snapshot-token")
    token.chmod(0o600)
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=str(token),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", poll_interval=1.0,
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=18082, token_file=str(token), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)

    async def fake_fetch(_device):
        return snapshot

    monkeypatch.setattr(snapshot_views, "fetch_snapshot_for_device",
                        fake_fetch)

    async def check():
        app = create_app(settings, {"inverter_home": catalogue}, str(database),
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            latest_response = await client.get(
                "/api/v1/devices/inverter_home/latest")
            assert latest_response.status == 200
            latest = await latest_response.json()
            cycle_id = latest["cycle"]["cycle_id"]
            assert cycle_id.startswith("omarchy:inverter_home:")

            # The Viewer passes the latest projected snapshot cycle_id here.
            # It must not resolve through local SQLite and return 404.
            all_response = await client.get(
                "/api/v1/devices/inverter_home/raw",
                params={"cycle_id": cycle_id, "block": "all"})
            assert all_response.status == 200, await all_response.text()
            payload = await all_response.json()
            assert payload["device_id"] == "inverter_home"
            assert payload["cycle_id"] == cycle_id
            by_name = {block["name"]: block for block in payload["blocks"]}
            assert {"ac", "pv", "battery", "state"} <= set(by_name)
            ac = by_name["ac"]
            assert ac["raw_words"]
            assert ac["registers"]
            assert ac["current_catalogue_mapping_matches_evidence"] is True
            assert any(register["definition"]
                       for register in ac["registers"])
            assert any(register["decoded_measurement_id"]
                       for register in ac["registers"])

            # A selected register block returns that block only.
            ac_response = await client.get(
                "/api/v1/devices/inverter_home/raw",
                params={"cycle_id": cycle_id, "block": "ac"})
            assert ac_response.status == 200
            ac_payload = await ac_response.json()
            assert [block["name"] for block in ac_payload["blocks"]] == ["ac"]

            # Internal selection works with the snapshot's actual block names.
            internal_response = await client.get(
                "/api/v1/devices/inverter_home/raw",
                params={"cycle_id": cycle_id, "block": "internal"})
            assert internal_response.status == 200
            internal_names = {
                block["name"] for block in (await internal_response.json())["blocks"]}
            assert {"state", "dc_bus_voltage"} <= internal_names

            # A stale projected cycle id from a just-superseded snapshot refresh
            # also serves the current snapshot instead of a false 404.
            previous_cycle = f"omarchy:inverter_home:{int(cycle_id.rsplit(':', 1)[1]) - 1}"
            stale_response = await client.get(
                "/api/v1/devices/inverter_home/raw",
                params={"cycle_id": previous_cycle, "block": "all"})
            assert stale_response.status == 200, await stale_response.text()
            stale_payload = await stale_response.json()
            assert stale_payload["cycle_id"] == cycle_id
            assert stale_payload["blocks"]

            # Register enrichment must not mutate the cached /latest projection.
            latest_again = await (await client.get(
                "/api/v1/devices/inverter_home/latest")).json()
            ac_again = next(
                block for block in latest_again["blocks"] if block["name"] == "ac")
            assert "registers" not in ac_again

    asyncio.run(check())
