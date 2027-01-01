"""Focused synthetic tests for summary metadata and raw-block reconstruction."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import CommunicationInterface, Device, Settings
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.client import SnapshotClient, SnapshotClientError
from ari_sofar.local_acquisition.ram_first import RamHistory, SummaryStore
from ari_sofar.reconstruction import (
    MISSING_AC_FIELDS, is_reconstructable_channel, reconstruct_series,
)
from ari_sofar.storage import Store
from ari_sofar.web import history_reconstruction, routes, snapshot_views
from ari_sofar.web.application import create_app
from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner,
)

TOKEN = "synthetic-token"


def _fresh_caches():
    snapshot_views.reset_snapshot_cache()
    history_reconstruction.reset_raw_observation_cache()


@pytest.fixture(autouse=True)
def _clear_viewer_caches():
    _fresh_caches()
    yield
    _fresh_caches()


def _configured_transport(values=None):
    transport = FakeReadTransport()
    for index in range(4):
        transport.words[0x0480 + index] = 0xFFFF
    transport.words[0x048D] = 2300      # ac_voltage_l1 = 230.0 V
    transport.words[0x048E] = 100       # inverter_current_l1 = 1.0 A
    transport.words[0x0492] = 200       # pcc_current_l1 = 2.0 A
    transport.words[0x048F] = 100       # inverter_active_power_l1 = 1000 W
    transport.words[0x0493] = (-30) & 0xFFFF  # pcc_active_power_l1 = -300 W
    transport.words[0x0586] = 100       # pv1_power = 1000 W
    transport.words[0x0589] = 40        # pv2_power = 400 W
    transport.words.update(values or {})
    return transport


def _viewer_service(tmp_path, owner, *, firmware="V120005"):
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        firmware=firmware, protocol_version="01.36",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)
    app = create_app(settings, {"inverter_home": catalogue}, str(database),
                     start_workers=False)
    return api, app, device, catalogue


def _run_cycles(owner, clock, transport, values=None, cycles=3):
    for index in range(cycles):
        if index:
            clock.advance(1.0)
        if values is not None:
            for address, value in values(index):
                transport.words[address] = value
        owner.run_cycle()
    owner.runtime.flush(timeout=3.0)


# ---------------------------------------------------------------------------
# Summary metadata: no full-table scans on status/history hot path
# ---------------------------------------------------------------------------

def test_summary_status_metadata_is_incremental_and_prune_accurate(tmp_path):
    path = tmp_path / "summaries.sqlite3"
    store = SummaryStore(path, device_id="inverter_home",
                         minute_retention_days=1, hour_retention_days=10,
                         day_retention_days=10)
    try:
        base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

        def row(bucket, channel, value=1.0):
            return {
                "device_id": "inverter_home", "bucket_start": bucket.isoformat(),
                "channel": channel, "unit": "W", "value": value,
                "min_value": value, "max_value": value, "first_value": value,
                "last_value": value, "sample_count": 60, "covered_seconds": 60.0,
                "expected_seconds": 60.0, "gap_count": 0, "quality": "complete",
                "delta_wh": None, "first_seen_at": bucket.isoformat(),
                "last_seen_at": (bucket + timedelta(seconds=60)).isoformat(),
                "delta_start_at": bucket.isoformat(),
                "delta_end_at": (bucket + timedelta(seconds=60)).isoformat(),
                "integration_basis": "exact", "quality_details": {},
                "max_gap_s": 1.0,
            }

        store.write_minute([row(base, "battery1_power")])
        status = store.status()
        assert status["counts"] == {"minute": 1, "hour": 1, "day": 1}
        assert status["oldest_recorded_at"] == base.replace(
            hour=0).isoformat()
        assert status["newest_recorded_at"] == base.isoformat()
        store.write_minute([row(base, "pv1_power")])
        store.write_minute([row(base + timedelta(hours=1), "battery1_power")])
        status = store.status()
        assert status["counts"] == {"minute": 3, "hour": 3, "day": 2}
        assert status["measurement_rows"] == 8
        assert status["newest_recorded_at"] == (
            base + timedelta(hours=1)).isoformat()
        # No SQL is executed on repeated status calls with no external write.
        statements = []
        store.db.set_trace_callback(statements.append)
        try:
            for _ in range(5):
                store.status()
        finally:
            store.db.set_trace_callback(None)
        assert statements == []
        # Manual SQL through the connection is detected and refreshed once.
        store.db.execute(
            """INSERT INTO summary_rows(
                device_id,resolution,bucket_start,channel,unit,value,
                sample_count,covered_seconds,expected_seconds,gap_count,quality)
                VALUES('inverter_home','minute',?,'manual_channel','W',2,60,
                       60,60,0,'complete')""",
            ((base + timedelta(minutes=5)).isoformat(),))
        store.db.commit()
        statements = []
        store.db.set_trace_callback(statements.append)
        try:
            refreshed = store.status()
        finally:
            store.db.set_trace_callback(None)
        assert refreshed["counts"]["minute"] == 4
        assert any("COUNT(*)" in statement for statement in statements)
        assert store.status()["counts"]["minute"] == 4
        # Prune by resolution keeps counts/bounds accurate.
        removed = store.prune(base + timedelta(days=2))
        assert removed >= 4
        status = store.status()
        assert status["counts"]["minute"] == 0
        assert status["counts"]["hour"] == 3
        assert status["counts"]["day"] == 2
        assert status["oldest_recorded_at"] == base.replace(
            hour=0).isoformat()
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Owner raw-block history and Viewer reconstruction
# ---------------------------------------------------------------------------

def test_owner_raw_history_endpoint_paginates_and_preserves_evidence(tmp_path):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token = (tmp_path / "api.token").read_text()
    try:
        _run_cycles(owner, clock, transport, cycles=3)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=5)).isoformat()
        client = SnapshotClient("127.0.0.1", port=api.port, token=token)
        try:
            first = client.fetch_raw_history(
                start=start, end=end, blocks=["ac"], limit=1)
            assert first["resolution"] == "exact_raw_block_observation"
            assert first["count"] == 1 and first["has_more"] is True
            observation = first["observations"][0]
            assert observation["block_name"] == "ac"
            assert observation["outcome"] == "success"
            assert observation["fresh"] is True
            assert observation["raw_words"][13] == 2300
            assert observation["catalogue_id"] == "sofar_hyd_g3_v06"
            assert observation["response_received_at"]
            assert observation["provenance"]["device_id"] == "inverter_home"
            assert first["window"]["retention_truncated"] is False
            second = client.fetch_raw_history(
                start=start, end=end, blocks=["ac"], limit=1,
                after=first["next_after"])
            assert second["count"] == 1
            assert second["observations"][0]["raw_block_id"] > \
                observation["raw_block_id"]
            invalid = pytest.raises(SnapshotClientError)
            with invalid as excinfo:
                client.fetch_raw_history(
                    start=start, end=end, blocks=["not_a_block"], limit=1)
            assert excinfo.value.category == "invalid_raw_history_query"
        finally:
            client.close()
        # Windowing before the retained raw start is explicitly marked.
        old = owner.raw_history(
            start=(clock.base - timedelta(seconds=10)).isoformat(),
            end=end, blocks=["ac"], limit=10)
        assert old["window"]["retention_truncated"] is True
        assert old["window"]["exact_samples"] is True
    finally:
        api.stop()
        owner.close()


def test_viewer_reconstructs_missing_supported_ac_channels_from_raw_blocks(
        tmp_path):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api, app, device, catalogue = _viewer_service(tmp_path, owner)
    try:
        def values(index):
            return [(0x048D, 2300 + index * 10), (0x048E, 100 + index),
                    (0x0492, 200 + index)]
        _run_cycles(owner, clock, transport, values=values, cycles=3)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=5)).isoformat()

        async def check():
            async with TestClient(TestServer(app)) as client:
                response = await client.get(
                    "/api/v1/devices/inverter_home/history/series",
                    params={"channel": "ac_voltage_l1", "start": start,
                            "end": end, "limit": 10})
                assert response.status == 200
                payload = await response.json()
                assert payload["resolution"] == "exact_raw_reconstructed"
                assert payload["history_source"] == "omarchy_raw_reconstruction"
                assert payload["exact_samples"] is True
                assert payload["window"]["retention_truncated"] is False
                samples = payload["samples"]
                assert [sample["value"] for sample in samples] == [
                    230.0, 231.0, 232.0]
                assert all(sample["unit"] == "V" for sample in samples)
                assert all(sample["quality"] == "fresh_success"
                           for sample in samples)
                assert all(sample["fresh"] is True for sample in samples)
                assert all(sample["capability_status"] == "supported"
                           for sample in samples)
                assert all(sample["raw_address"] == 0x48D
                           for sample in samples)
                assert all(sample["catalogue_id"] == "sofar_hyd_g3_v06"
                           for sample in samples)
                assert all(sample["decoder_version"] for sample in samples)
                assert [sample["response_received_at"] for sample in samples] == [
                    (clock.base + timedelta(seconds=index)).isoformat()
                    for index in range(3)]
                assert len({sample["measurement_id"] for sample in samples}) == 3
                assert "derivation" not in samples[0]
                # Missing supported currents reconstruct independently.
                for channel, expected in (
                        ("inverter_current_l1", [1.0, 1.01, 1.02]),
                        ("pcc_current_l1", [2.0, 2.01, 2.02])):
                    page = await (await client.get(
                        "/api/v1/devices/inverter_home/history/series",
                        params={"channel": channel, "start": start,
                                "end": end, "limit": 10})).json()
                    assert [round(sample["value"], 3)
                            for sample in page["samples"]] == expected
                # /history route uses the same reconstructed evidence.
                direct = await (await client.get(
                    "/api/v1/devices/inverter_home/history",
                    params={"channel": "ac_voltage_l1", "start": start,
                            "end": end, "limit": 2})).json()
                assert [sample["value"] for sample in direct["samples"]] == [
                    230.0, 231.0]
                assert direct["has_more"] is True
                assert direct["resolution"] == "exact_raw_reconstructed"

        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_viewer_reconstructs_derived_channels_and_preserves_withholding(
        tmp_path):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api, app, device, catalogue = _viewer_service(tmp_path, owner)
    try:
        _run_cycles(owner, clock, transport, cycles=2)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=5)).isoformat()

        async def check():
            async with TestClient(TestServer(app)) as client:
                expectations = {
                    "inverter_apparent_power_l1": (230.0, "VA"),
                    "inverter_calculated_pf_l1": (1000.0 / 230.0, "1"),
                    "pcc_voltage_estimated_l1": (230.0, "V"),
                    "pcc_apparent_power_l1": (460.0, "VA"),
                    "pcc_calculated_pf_l1": (-300.0 / 460.0, "1"),
                    "pv_interface_combined_power": (1400.0, "W"),
                }
                for channel, (expected, unit) in expectations.items():
                    response = await client.get(
                        "/api/v1/devices/inverter_home/history/series",
                        params={"channel": channel, "start": start,
                                "end": end, "limit": 10})
                    assert response.status == 200
                    payload = await response.json()
                    assert payload["resolution"] == "exact_raw_reconstructed"
                    assert len(payload["samples"]) == 2
                    for sample in payload["samples"]:
                        assert sample["value"] == pytest.approx(expected)
                        assert sample["unit"] == unit
                        assert sample["calculated"] or sample["estimated"]
                        assert sample["source"] == "omarchy_raw_reconstruction"
                        assert sample["location"]
                        assert sample["definition_status"] == \
                            "calculated_from_stored_sources"
                        assert sample["catalogue_identity_status"] == \
                            "current_catalogue_identity_matches"
                        assert sample["catalogue_id"] == "sofar_hyd_g3_v06"
                        assert sample["derivation"]["formula"]
                        assert sample["sources"]
                compact = await (await client.get(
                    "/api/v1/devices/inverter_home/history/series",
                    params={"channel": "inverter_apparent_power_l1",
                            "start": start, "end": end, "limit": 10,
                            "compact": "1"})).json()
                assert compact["response_contract"] == \
                    "calculated_series_compact_v1"
                assert "derivation" not in compact["samples"][0]
                assert compact["samples"][0]["evidence_ref"]["kind"] == \
                    "omarchy_raw_block_observation"

        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_reconstruction_preserves_unsupported_mask_missing_blocks_and_stale_state():
    # Pure reconstruction test with two observations preserving raw evidence.
    raw_words = [0xFFFF] * 4 + [0] * 58
    raw_words[13] = 2300       # voltage L1
    raw_words[14] = 100        # inverter current L1
    raw_words[15] = 100        # inverter active power L1 = 1000 W
    raw_words[18] = 200        # pcc current L1 = 2 A
    raw_words[19] = (-30) & 0xFFFF  # pcc active power L1 = -300 W
    raw_words[0x494 - 0x480] = 50  # pcc reactive power L1 = 500 var
    # Mark 0x0494 (PCC reactive L1) unsupported by clearing mask bit offset 20.
    raw_words[2] &= ~(1 << 4)
    observation = {
        "raw_block_id": 7, "sequence": 3, "block_name": "ac",
        "raw_words": raw_words, "outcome": "success", "fresh": True,
        "request_started_at": "2026-01-01T00:00:00+00:00",
        "response_received_at": "2026-01-01T00:00:01+00:00",
        "recorded_at": "2026-01-01T00:00:01+00:00",
        "observed_sequence": 3, "catalogue_id": "sofar_hyd_g3_v06",
        "catalogue_version": "0.6.0", "provenance": {"device_id": "inverter_home"},
        "error_category": None, "error": None,
    }
    samples, meta = reconstruct_series(
        "pcc_reactive_power_l1", [observation], device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
    assert len(samples) == 1
    assert samples[0]["value"] == pytest.approx(500.0)  # I16 scale 10 => 50*10
    assert samples[0]["capability_status"] == "unsupported"
    assert samples[0]["raw_address"] == 0x0494
    assert samples[0]["measurement_id"] == 7
    # Failed/missing raw block observation produces explicit null, not invented data.
    failed = {
        **observation, "raw_block_id": 8, "sequence": 4, "raw_words": None,
        "outcome": "communication_error", "fresh": False,
        "error_category": "transport_timeout", "error": "synthetic timeout",
        "response_received_at": "2026-01-01T00:00:02+00:00",
        "recorded_at": "2026-01-01T00:00:02+00:00",
    }
    failed_samples, failed_meta = reconstruct_series(
        "ac_voltage_l1", [failed], device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
    assert failed_samples[0]["value"] is None
    assert failed_samples[0]["quality"] == "communication_error"
    assert failed_samples[0]["fresh"] is False
    assert failed_samples[0]["outcome"] == "communication_error"
    assert failed_samples[0]["error_category"] == "transport_timeout"
    assert failed_meta["missing_samples"] == 1
    # PCC estimate with stale operating state is withheld, never calculated.
    state = {
        "raw_block_id": 1, "sequence": 1, "block_name": "state",
        "raw_words": [2], "outcome": "success", "fresh": True,
        "response_received_at": "2026-01-01T00:00:00+00:00",
        "recorded_at": "2026-01-01T00:00:00+00:00",
        "catalogue_id": "sofar_hyd_g3_v06", "catalogue_version": "0.6.0",
        "provenance": {"device_id": "inverter_home"},
    }
    stale_ac = dict(observation)
    stale_ac["response_received_at"] = "2026-01-01T00:02:00+00:00"
    stale_ac["recorded_at"] = "2026-01-01T00:02:00+00:00"
    withheld, withheld_meta = reconstruct_series(
        "pcc_voltage_estimated_l1", [stale_ac], device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        state_observations=[state])
    assert withheld == []
    assert withheld_meta["withheld_samples"] == 1
    assert any("stale" in reason for reason in withheld_meta["withheld_reasons"])
    # Unsupported phase active power prevents qualified PF/non-active derivation.
    unsupported_raw = list(raw_words)
    unsupported_raw[3] &= ~(1 << 15)  # mark inverter_active_power_l1 unsupported
    unsupported_observation = {
        **observation, "raw_block_id": 9,
        "raw_words": unsupported_raw,
    }
    pf_samples, pf_meta = reconstruct_series(
        "inverter_calculated_pf_l1", [unsupported_observation],
        device_id="inverter_home", catalogue_id="sofar_hyd_g3_v06",
        catalogue_version="0.6.0")
    assert pf_samples == []
    assert pf_meta["withheld_samples"] == 1
    # Mask-unsupported source is still reconstructable as diagnostic direct evidence.
    p_samples, _ = reconstruct_series(
        "pcc_reactive_power_l1", [unsupported_observation],
        device_id="inverter_home", catalogue_id="sofar_hyd_g3_v06",
        catalogue_version="0.6.0")
    assert p_samples[0]["value"] is not None
    assert p_samples[0]["capability_status"] == "unsupported"


def test_viewer_reconstruction_incremental_paging_and_bounded_cache(tmp_path):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api, app, device, catalogue = _viewer_service(tmp_path, owner)
    try:
        def values(index):
            return [(0x048D, 2300 + index * 10)]
        _run_cycles(owner, clock, transport, values=values, cycles=5)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=10)).isoformat()

        async def check():
            async with TestClient(TestServer(app)) as client:
                url = "/api/v1/devices/inverter_home/history/series"
                first = await (await client.get(url, params={
                    "channel": "ac_voltage_l1", "start": start, "end": end,
                    "limit": 2})).json()
                # Newest bounded page returned chronologically.
                assert [s["value"] for s in first["samples"]] == [233.0, 234.0]
                assert first["has_more"] is True
                assert first["oldest_id"] == first["samples"][0]["measurement_id"]
                before = await (await client.get(url, params={
                    "channel": "ac_voltage_l1", "start": start, "end": end,
                    "limit": 2, "before": first["oldest_id"]})).json()
                assert [s["value"] for s in before["samples"]] == [231.0, 232.0]
                assert before["has_more"] is True
                oldest = await (await client.get(url, params={
                    "channel": "ac_voltage_l1", "start": start, "end": end,
                    "limit": 2, "before": before["oldest_id"]})).json()
                assert [s["value"] for s in oldest["samples"]] == [230.0]
                assert oldest["has_more"] is False
                # Append one acquisition cycle; incremental request returns only it.
                clock.advance(1.0)
                transport.words[0x048D] = 2340
                owner.run_cycle()
                owner.runtime.flush(timeout=3.0)
                new_end = (clock.base + timedelta(seconds=10)).isoformat()
                cursor = max(s["measurement_id"] for s in first["samples"])
                incremental = await (await client.get(url, params={
                    "channel": "ac_voltage_l1", "start": start, "end": new_end,
                    "limit": 10, "after": cursor})).json()
                assert [s["value"] for s in incremental["samples"]] == [234.0]
                assert incremental["samples"][0]["measurement_id"] > cursor
                # Bounded cache never exceeds its configured observation limit.
                stats = history_reconstruction.raw_observation_cache().stats()
                assert stats["entries"] <= stats["max_entries"]
                assert all(count <= stats["max_observations"]
                           for count in stats["observations"])
                # A catalogue channel the owner does not record remains an
                # explicit channel-not-recorded result, not a 500.
                unavailable = await client.get(
                    "/api/v1/devices/inverter_home/history/series",
                    params={"channel": "energy_counter_candidate_0684",
                            "start": start, "end": end, "limit": 10})
                assert unavailable.status == 200
                unavailable_payload = await unavailable.json()
                assert unavailable_payload["history_unavailable"]["category"] == \
                    "channel_not_recorded"

        asyncio.run(check())
    finally:
        api.stop()
        owner.close()



def test_raw_cache_does_not_claim_coverage_across_incremental_cursor_gap():
    """Reproducer: cached IDs 1-11 + incremental after 20 must not make 1-30 complete."""

    async def check():
        base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        observations = [{
            "raw_block_id": index,
            "sequence": index,
            "block_name": "ac",
            "recorded_at": (base + timedelta(seconds=index)).isoformat(),
            "response_received_at": (base + timedelta(seconds=index)).isoformat(),
            "request_started_at": (base + timedelta(seconds=index)).isoformat(),
            "outcome": "success", "fresh": True, "raw_words": [1] * 62,
            "catalogue_id": "synthetic", "catalogue_version": "1",
            "provenance": {"device_id": "fixture"},
        } for index in range(1, 31)]
        device = SimpleNamespace(
            id="fixture", transport="shared_snapshot", address="127.0.0.1",
            port=18082, token_file="/tmp/unused-token", firmware="V120005",
            protocol_version="01.36")
        interface = SimpleNamespace(
            id="local_snapshot", address="127.0.0.1", port=18082,
            token_file="/tmp/unused-token")
        calls = []

        async def fetch_page(_device, _interface, *, start, end, blocks,
                             limit, after):
            calls.append({"start": start, "end": end, "blocks": list(blocks),
                          "limit": limit, "after": after})
            start_dt = datetime.fromisoformat(start)
            end_dt = datetime.fromisoformat(end)
            rows = [
                dict(row) for row in observations
                if start_dt <= datetime.fromisoformat(row["recorded_at"]) <= end_dt
                and (after is None or row["raw_block_id"] > after)
            ]
            page = rows[:limit]
            has_more = len(rows) > len(page)
            return {
                "contract": "ari_sofar_local_acquisition_raw_history_v1",
                "device_id": "fixture", "read_only": True,
                "physical_write_capability": False,
                "history_session": "session-1",
                "catalogue_id": "synthetic", "catalogue_version": "1",
                "raw_history_seconds": 900.0,
                "observations": page,
                "has_more": has_more,
                "next_after": page[-1]["raw_block_id"] if has_more and page else None,
                "retention": {
                    "oldest_available_at": observations[0]["recorded_at"],
                    "newest_available_at": observations[-1]["recorded_at"],
                },
                "window": {
                    "oldest_available_at": observations[0]["recorded_at"],
                    "newest_available_at": observations[-1]["recorded_at"],
                    "retention_truncated": False,
                },
            }

        start = base.isoformat()
        first_end = (base + timedelta(seconds=11)).isoformat()
        full_end = (base + timedelta(seconds=30)).isoformat()
        first, first_meta = await history_reconstruction.load_raw_block_observations(
            device, interface, "ac", start, first_end, fetch_page=fetch_page)
        assert [row["raw_block_id"] for row in first] == list(range(1, 12))
        assert first_meta["cache_complete_window"] is True
        assert calls[-1]["after"] is None

        incremental, incremental_meta = (
            await history_reconstruction.load_raw_block_observations(
                device, interface, "ac", start, full_end,
                fetch_page=fetch_page, after=20))
        assert [row["raw_block_id"] for row in incremental] == list(range(21, 31))
        assert calls[-1]["after"] == 20
        assert incremental_meta["cache_complete_window"] is False

        complete, complete_meta = (
            await history_reconstruction.load_raw_block_observations(
                device, interface, "ac", start, full_end, fetch_page=fetch_page))
        assert [row["raw_block_id"] for row in complete] == list(range(1, 31))
        assert calls[-1]["after"] is None
        assert complete_meta["cache_complete_window"] is True
        assert len(calls) == 3

        cached, cached_meta = await history_reconstruction.load_raw_block_observations(
            device, interface, "ac", start, full_end, fetch_page=fetch_page)
        assert [row["raw_block_id"] for row in cached] == list(range(1, 31))
        assert cached_meta["cache_hit"] is True
        assert cached_meta["cache_complete_window"] is True
        assert len(calls) == 3
        stats = history_reconstruction.raw_observation_cache().stats()
        assert stats["entries"] <= stats["max_entries"]
        assert all(count <= stats["max_observations"]
                   for count in stats["observations"])

    asyncio.run(check())


def test_shared_snapshot_series_incremental_uses_owner_pagination(
        tmp_path, monkeypatch):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api, app, device, catalogue = _viewer_service(tmp_path, owner)
    # battery1_power remains on the ordinary owner history/summary path;
    # AC/PV channels now reconstruct from retained raw blocks.
    channel = "battery1_power"
    base = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    start = base.isoformat()
    end = (base + timedelta(seconds=1000)).isoformat()
    calls = []

    def sample(index):
        at = (base + timedelta(seconds=index)).isoformat()
        return {
            "device_id": "inverter_home", "measurement_id": index,
            "sequence": index, "name": channel, "series_id": channel,
            "value": float(index), "unit": "W", "quality": "fresh",
            "outcome": "success", "fresh": True, "error_category": None,
            "error": None, "source": "omarchy_summary",
            "catalogue_id": catalogue.id,
            "catalogue_version": catalogue.version,
            "decoder_version": "synthetic-decoder/1",
            "recorded_at": at, "response_received_at": at,
            "request_started_at": None, "resolution": "minute",
            "aggregation": "mean", "sample_count": 60,
        }

    def page_payload(rows, *, has_more, next_after):
        return {
            "contract": "ari_sofar_local_acquisition_history_v1",
            "device_id": "inverter_home", "enabled": True,
            "start": start, "end": end, "channels": [channel],
            "limit": 5000, "after": None,
            "samples": rows, "has_more": has_more,
            "next_after": next_after, "next_cursor": None,
            "resolution": "minute", "history_source": "summaries",
            "history_session": "session-route-1",
            "storage": {"mode": "summaries", "measurement_rows": 900},
            "retention": {"mode": "summaries", "summary_retention_days": 7},
            "window": {"requested_start": start, "requested_end": end,
                       "resolution": "minute", "exact_samples": False},
            "query_error": None, "read_only": True,
            "physical_write_capability": False,
        }

    async def fake_fetch_local_history(
            _device, *, start=None, end=None, channels=None, limit=1000,
            after=None, include_raw=False):
        calls.append({"start": start, "end": end,
                      "channels": list(channels or []), "limit": limit,
                      "after": after, "include_raw": include_raw})
        if after is None:
            # The old route fetched the complete 900-row owner window before
            # applying the Viewer-side incremental cursor.
            return page_payload([sample(index) for index in range(1, 901)],
                                has_more=False, next_after=None)
        rows = [sample(index) for index in range(after + 1, 901)]
        page = rows[:limit]
        has_more = len(rows) > len(page)
        return page_payload(
            page, has_more=has_more,
            next_after=page[-1]["measurement_id"] if has_more and page else None)

    monkeypatch.setattr(routes, "_fetch_local_history", fake_fetch_local_history)
    try:
        async def check():
            async with TestClient(TestServer(app)) as client:
                url = "/api/v1/devices/inverter_home/history/series"
                params = {"channel": channel, "start": start, "end": end,
                          "limit": 3}
                first = await (await client.get(url, params=params)).json()
                assert [row["measurement_id"] for row in first["samples"]] == [
                    898, 899, 900]
                assert first["has_more"] is True
                assert first["oldest_id"] == 898 and first["newest_id"] == 900
                assert len(calls) == 1
                assert calls[0]["limit"] == 5000 and calls[0]["after"] is None

                calls.clear()
                before = await (await client.get(url, params={
                    **params, "before": first["oldest_id"]})).json()
                assert [row["measurement_id"] for row in before["samples"]] == [
                    895, 896, 897]
                assert before["has_more"] is True
                assert len(calls) == 1
                assert calls[0]["limit"] == 5000 and calls[0]["after"] is None

                calls.clear()
                incremental = await (await client.get(url, params={
                    **params, "after": 897})).json()
                assert [row["measurement_id"] for row in incremental["samples"]] == [
                    898, 899, 900]
                assert incremental["has_more"] is False
                assert incremental["oldest_id"] == 898
                assert incremental["newest_id"] == 900
                assert incremental["next_after"] is None
                # Only the three incremental rows cross the Owner boundary.
                assert calls == [{
                    "start": start, "end": end, "channels": [channel],
                    "limit": 3, "after": 897, "include_raw": False}]
                assert incremental["resolution"] == "minute"
                assert incremental["history_source"] == "summaries"
                assert incremental["history_session"] == "session-route-1"
                assert incremental["retention"]["summary_retention_days"] == 7
                assert incremental["storage"]["measurement_rows"] == 900
                assert incremental["window"]["resolution"] == "minute"
                assert incremental["samples"][0]["recorded_at"] == sample(898)[
                    "recorded_at"]
                assert incremental["samples"][0]["source"] == "omarchy_summary"
                assert incremental["samples"][0]["catalogue_id"] == catalogue.id
                assert incremental["samples"][0]["decoder_version"] ==                     "synthetic-decoder/1"
                assert incremental["samples"][0]["definition_status"] ==                     "current_catalogue_identity_matches"

        asyncio.run(check())
    finally:
        api.stop()
        owner.close()

def test_local_history_reconstructs_single_missing_channel_and_invalid_is_400(
        tmp_path, monkeypatch):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(database=str(database), catalogue_path="",
                        devices=(device,), retention_hours=6)
    try:
        _run_cycles(owner, clock, transport, cycles=2)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=5)).isoformat()

        async def check():
            app = create_app(settings, {"inverter_home": catalogue},
                             str(database), start_workers=False)
            async with TestClient(TestServer(app)) as client:
                response = await client.get(
                    "/api/v1/devices/inverter_home/local-history",
                    params={"channel": "ac_voltage_l1", "start": start,
                            "end": end, "limit": 10})
                assert response.status == 200
                payload = await response.json()
                assert payload["resolution"] == "exact_raw_reconstructed"
                assert [s["value"] for s in payload["samples"]] == [230.0, 230.0]
                assert payload["viewer_source"] == \
                    "local_history_raw_reconstruction"
                # Invalid owner query classification: 400, not a misleading
                # channel_not_recorded 200 or an unhandled 500.
                async def invalid(*_args, **_kwargs):
                    raise SnapshotClientError(
                        "invalid_history_query",
                        category="invalid_history_query")
                monkeypatch.setattr(routes, "_fetch_local_history", invalid)
                bad = await client.get(
                    "/api/v1/devices/inverter_home/local-history",
                    params={"channel": "battery1_power", "start": start,
                            "end": end, "limit": 10})
                assert bad.status == 400
                bad_payload = await bad.json()
                assert bad_payload["error_category"] == "invalid_history_request"

        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


# ---------------------------------------------------------------------------
# Compact 60-minute raw-block storage and 4-series exact retrieval
# ---------------------------------------------------------------------------

def _raw_ac_words(index=0, active_w=100):
    words = [0] * 62
    words[0:4] = [0xFFFF] * 4
    words[4] = 5000              # ac_frequency = 50 Hz
    words[5] = active_w          # inverter_active_power_total = active_w * 10 W
    words[8] = (-20) & 0xFFFF    # pcc_active_power_total = -200 W
    words[13] = 2300             # ac_voltage_l1 = 230 V
    words[14] = 100              # inverter_current_l1 = 1 A
    words[15] = active_w         # inverter_active_power_l1 = active_w * 10 W
    words[18] = 200              # pcc_current_l1 = 2 A
    words[19] = (-30) & 0xFFFF   # pcc_active_power_l1 = -300 W
    return words


def _synthetic_cycle(index, at, *, catalogue_id="sofar_hyd_g3_v06",
                     catalogue_version="0.6.0"):
    stamp = at.isoformat()
    provenance = {
        "source": "local_acquisition", "device_id": "inverter_home",
        "owner_id": "synthetic-owner", "acquisition_sequence": index + 1,
        "catalogue_id": catalogue_id, "catalogue_version": catalogue_version,
        "write_capability": False,
    }
    def block(name, words, outcome="success", fresh=True,
              error_category=None, error=None):
        return {
            "block_name": name, "raw_words": words, "outcome": outcome,
            "fresh": fresh, "error_category": error_category, "error": error,
            "request_started_at": stamp, "response_received_at": stamp,
            "recorded_at": stamp, "observed_sequence": index + 1,
            "catalogue_id": catalogue_id,
            "catalogue_version": catalogue_version,
            "provenance": dict(provenance),
        }
    blocks = {
        "ac": block("ac", _raw_ac_words(index, 100 + (index % 10))),
        "pv": block("pv", [2300, 100, 100, 2295, 100, 40]),
        # Non-special blocks retain only packed raw words for include_raw.
        "battery": [100],
    }
    if index % 5 == 0:
        blocks["state"] = block("state", [2])
    samples = [{
        "name": "battery1_power", "value": 100.0, "unit": "W",
        "quality": "fresh_success", "outcome": "success", "fresh": True,
        "error_category": None, "error": None,
        "semantic_status": "provisional", "sign_status": "unvalidated_preserved",
        "catalogue_id": catalogue_id, "catalogue_version": catalogue_version,
        "decoder_version": "synthetic-decoder/1",
        "source": "local_acquisition", "block_name": "battery",
        "observed_sequence": index + 1, "request_started_at": stamp,
        "response_received_at": stamp, "recorded_at": stamp,
    }]
    return blocks, samples


def test_compact_raw_store_retains_60_minutes_with_exact_semantics():
    ring = RamHistory()
    assert ring.history_seconds == 900.0
    assert ring.raw_history_seconds == 3600.0
    assert ring.max_raw_cycles == 3660
    base = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
    for index in range(3600):
        at = base + timedelta(seconds=index)
        blocks, samples = _synthetic_cycle(index, at)
        ring.add_snapshot({"sequence": index + 1, "device_id": "inverter_home"},
                          samples, at, blocks)
    end = base + timedelta(seconds=3599)
    raw = ring.query_raw_blocks(blocks=["ac"], start=base, end=end, limit=5000,
                                after=None)
    assert raw["available_observations"] == 3600
    assert raw["has_more"] is False
    assert len(raw["observations"]) == 3600
    assert raw["oldest_available_at"] == base.isoformat()
    assert raw["newest_available_at"] == end.isoformat()
    observations = raw["observations"]
    ids = [item["raw_block_id"] for item in observations]
    assert ids == sorted(ids) and len(set(ids)) == 3600
    first = observations[0]
    assert first["block_name"] == "ac"
    assert first["outcome"] == "success" and first["fresh"] is True
    assert first["recorded_at"] == base.isoformat()
    assert first["observed_sequence"] == 1
    assert first["catalogue_id"] == "sofar_hyd_g3_v06"
    assert first["catalogue_version"] == "0.6.0"
    assert first["raw_words"] == _raw_ac_words(0, 100)
    assert first["provenance"]["acquisition_sequence"] == 1
    assert first["provenance"]["write_capability"] is False
    assert "raw_words" in first and "provenance" in first
    # Returned observations/provenance are independent of the compact store.
    first["raw_words"][13] = 1
    first["provenance"]["device_id"] = "mutated"
    again = ring.query_raw_blocks(blocks=["ac"], start=base, end=end, limit=1,
                                  after=None)
    assert again["observations"][0]["raw_words"][13] == 2300
    assert again["observations"][0]["provenance"]["device_id"] == "inverter_home"
    # State observations retain their own timestamps (720 = 3600 / 5).
    state = ring.query_raw_blocks(blocks=["state"], start=base, end=end,
                                  limit=5000, after=None)
    assert state["available_observations"] == 720
    assert all(item["raw_words"] == [2] for item in state["observations"])
    # Decoded ring still follows its 15-minute retention while include_raw
    # resolves packed non-special raw words exactly.
    decoded = ring.query(start=base, end=end, channels=["battery1_power"],
                         limit=5000, after=None, include_raw=True)
    assert 900 <= len(decoded["samples"]) <= 901
    assert decoded["samples"][0]["recorded_at"] >= (
        base + timedelta(seconds=2699)).isoformat()
    assert decoded["samples"][-1]["raw_words"] == [100]
    # Four active-power series over 60 minutes: 14,400 exact samples.
    total_samples = 0
    for channel, expected in (
            ("inverter_active_power_total", 1000.0 + (3599 % 10) * 10.0),
            ("inverter_active_power_l1", 1000.0 + (3599 % 10) * 10.0),
            ("inverter_active_power_l2", 0.0),
            ("inverter_active_power_l3", 0.0)):
        samples, meta = reconstruct_series(
            channel, observations, device_id="inverter_home",
            catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
        assert len(samples) == 3600
        assert meta["observations"] == 3600
        assert samples[0]["recorded_at"] == base.isoformat()
        assert samples[-1]["recorded_at"] == end.isoformat()
        assert samples[-1]["value"] == pytest.approx(expected)
        assert all(sample["resolution"] == "exact_raw_reconstructed"
                   for sample in samples)
        total_samples += len(samples)
    assert total_samples == 14400
    # Calculated PCC channel also reconstructs the full 60-minute window from
    # compact AC observations and the retained state timeline.
    pcc_samples, pcc_meta = reconstruct_series(
        "pcc_apparent_power_l1", observations, device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        state_observations=state["observations"])
    assert len(pcc_samples) == 3600
    assert pcc_meta["withheld_samples"] == 0
    assert pcc_samples[-1]["value"] == pytest.approx(230.0 * 2.0)
    assert pcc_samples[-1]["estimated"] is True
    # Retention is bounded by time: oldest cycles age out while the inclusive
    # 3600 s span retains 3601 1 Hz cycles (+1 s makes 3602 before eviction).
    for index in (3600, 3601, 3602):
        at = base + timedelta(seconds=index)
        blocks, samples = _synthetic_cycle(index, at)
        ring.add_snapshot({"sequence": index + 1, "device_id": "inverter_home"},
                          samples, at, blocks)
    retained = ring.query_raw_blocks(
        blocks=["ac"], start=base, end=base + timedelta(seconds=3602),
        limit=5000, after=None)
    assert retained["available_observations"] == 3601
    assert retained["oldest_available_at"] == (
        base + timedelta(seconds=2)).isoformat()
    assert retained["newest_available_at"] == (
        base + timedelta(seconds=3602)).isoformat()
    # Independent cycle-count bound and explicit missing/failed raw evidence.
    capped = RamHistory(history_seconds=30.0, raw_history_seconds=10000.0,
                        max_raw_cycles=3)
    for index in range(5):
        at = base + timedelta(seconds=index)
        blocks, samples = _synthetic_cycle(index, at)
        capped.add_snapshot({"sequence": index + 1,
                             "device_id": "inverter_home"},
                            samples, at, blocks)
    capped_raw = capped.query_raw_blocks(
        blocks=["ac"], start=base, end=base + timedelta(seconds=4),
        limit=10, after=None)
    assert capped_raw["available_observations"] == 3
    assert capped_raw["oldest_available_at"] == (
        base + timedelta(seconds=2)).isoformat()
    capped_decoded = capped.query(
        start=base, end=base + timedelta(seconds=4), channels=["battery1_power"],
        limit=10, after=None, include_raw=False)
    assert len(capped_decoded["samples"]) == 5
    failed_ring = RamHistory()
    failed_at = base + timedelta(seconds=10)
    failed_record = {
        "block_name": "ac", "raw_words": None, "outcome": "communication_error",
        "fresh": False, "error_category": "transport_timeout",
        "error": "synthetic timeout",
        "request_started_at": failed_at.isoformat(),
        "response_received_at": failed_at.isoformat(),
        "recorded_at": failed_at.isoformat(), "observed_sequence": 99,
        "catalogue_id": "sofar_hyd_g3_v06", "catalogue_version": "0.6.0",
        "provenance": {"source": "local_acquisition", "attempt": 2},
    }
    failed_ring.add_snapshot({"sequence": 99, "device_id": "inverter_home"},
                             [], failed_at, {"ac": failed_record})
    failed = failed_ring.query_raw_blocks(
        blocks=["ac"], start=failed_at, end=failed_at, limit=10, after=None)
    item = failed["observations"][0]
    assert item["raw_words"] is None
    assert item["outcome"] == "communication_error"
    assert item["fresh"] is False
    assert item["error_category"] == "transport_timeout"
    assert item["error"] == "synthetic timeout"
    assert item["provenance"] == {"source": "local_acquisition", "attempt": 2}
    assert item["raw_block_id"] == 1


def test_owner_raw_history_reports_compact_60_minute_retention(tmp_path):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    try:
        _run_cycles(owner, clock, transport, cycles=3)
        start = clock.base.isoformat()
        end = (clock.base + timedelta(seconds=5)).isoformat()
        result = owner.raw_history(start=start, end=end, blocks=["ac"],
                                   limit=10)
        assert result["raw_history_seconds"] == 3600.0
        assert result["retention"]["history_seconds"] == 3600.0
        assert result["retention"]["decoded_history_seconds"] == 900.0
        assert result["retention"]["maximum_raw_cycles"] == 3660
        assert result["window"]["retention_truncated"] is False
        status = owner.runtime.status()
        assert status["ram_history"]["history_seconds"] == 900.0
    finally:
        api.stop()
        owner.close()


def test_viewer_history_series_reconstructs_60_minutes_14400_samples(
        tmp_path, monkeypatch):
    clock = FakeClock()
    transport = _configured_transport()
    owner, _ = _owner(tmp_path, transport, clock)
    api, app, device, catalogue = _viewer_service(tmp_path, owner)
    base = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
    try:
        for index in range(3600):
            at = base + timedelta(seconds=index)
            blocks, _samples = _synthetic_cycle(
                index, at, catalogue_id=catalogue.id,
                catalogue_version=catalogue.version)
            owner.runtime.ring.add_snapshot(
                {"sequence": index + 1, "device_id": "inverter_home"},
                [], at, blocks)
        end = base + timedelta(seconds=3599)
        original_fetch = routes._fetch_local_raw_history
        fetch_calls = []

        async def counted_fetch(device_arg, **kwargs):
            page = await original_fetch(device_arg, **kwargs)
            fetch_calls.append({
                "blocks": list(kwargs.get("blocks") or []),
                "after": kwargs.get("after"),
                "limit": kwargs.get("limit"),
                "count": page.get("count"),
                "observations": len(page.get("observations") or []),
            })
            return page

        monkeypatch.setattr(routes, "_fetch_local_raw_history", counted_fetch)
        channels = [
            "inverter_active_power_l1", "inverter_active_power_l2",
            "inverter_active_power_l3", "inverter_active_power_total",
        ]

        async def check():
            async with TestClient(TestServer(app)) as client:
                url = "/api/v1/devices/inverter_home/history/series"
                params = {"start": base.isoformat(), "end": end.isoformat(),
                          "limit": 5000}
                responses = await asyncio.gather(*[
                    client.get(url, params={"channel": channel, **params})
                    for channel in channels
                ])
                total = 0
                payloads = {}
                for channel, response in zip(channels, responses):
                    assert response.status == 200
                    payload = await response.json()
                    assert payload["resolution"] == "exact_raw_reconstructed"
                    assert payload["history_source"] == \
                        "omarchy_raw_reconstruction"
                    assert payload["exact_samples"] is True
                    assert payload["window"]["retention_truncated"] is False
                    assert payload["retention"]["raw_history_seconds"] == 3600
                    samples = payload["samples"]
                    assert len(samples) == 3600
                    assert samples[0]["recorded_at"] == base.isoformat()
                    assert samples[-1]["recorded_at"] == end.isoformat()
                    assert samples[0]["raw_block_id"] > 0
                    total += len(samples)
                    payloads[channel] = payload
                assert total == 14400
                # Four concurrent series share one full retained AC raw page
                # (no repeated full-window owner downloads).
                assert len(fetch_calls) == 1
                assert fetch_calls[0]["blocks"] == ["ac"]
                assert fetch_calls[0]["after"] is None
                assert fetch_calls[0]["observations"] == 3600
                stats = history_reconstruction.raw_observation_cache().stats()
                assert stats["max_observations"] == 4096
                assert stats["observations"] == [3600]
                # A subsequent full-window request is served entirely from
                # the bounded raw-observation cache.
                cached = await (await client.get(url, params={
                    "channel": "pcc_active_power_total", **params})).json()
                assert len(cached["samples"]) == 3600
                assert len(fetch_calls) == 1
                # One new cycle arrives: the incremental cursor transfers only
                # the new raw observation and returns the new exact sample.
                extra_at = base + timedelta(seconds=3600)
                extra_blocks, _extra_samples = _synthetic_cycle(
                    3600, extra_at, catalogue_id=catalogue.id,
                    catalogue_version=catalogue.version)
                owner.runtime.ring.add_snapshot(
                    {"sequence": 3601, "device_id": "inverter_home"},
                    [], extra_at, extra_blocks)
                cursor = payloads["inverter_active_power_l1"]["newest_id"]
                incremental = await (await client.get(url, params={
                    "channel": "inverter_active_power_l1",
                    "start": base.isoformat(), "end": extra_at.isoformat(),
                    "limit": 5000, "after": cursor})).json()
                assert len(incremental["samples"]) == 1
                assert incremental["samples"][0]["recorded_at"] == \
                    extra_at.isoformat()
                assert incremental["samples"][0]["measurement_id"] > cursor
                assert len(fetch_calls) == 2
                assert fetch_calls[1]["after"] == cursor
                assert fetch_calls[1]["observations"] == 1

        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_raw_cache_pagination_bound_and_60_minute_coalescing(monkeypatch):
    base = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
    end = base + timedelta(seconds=3599)
    observations = [{
        "raw_block_id": index + 1,
        "sequence": index + 1,
        "block_name": "ac",
        "recorded_at": (base + timedelta(seconds=index)).isoformat(),
        "response_received_at": (base + timedelta(seconds=index)).isoformat(),
        "request_started_at": (base + timedelta(seconds=index)).isoformat(),
        "outcome": "success", "fresh": True,
        "raw_words": _raw_ac_words(index, 100),
        "catalogue_id": "synthetic", "catalogue_version": "1",
        "provenance": {"device_id": "fixture", "acquisition_sequence": index + 1},
    } for index in range(3600)]
    device = SimpleNamespace(
        id="fixture", transport="shared_snapshot", address="127.0.0.1",
        port=18082, token_file="/tmp/unused-token", firmware="V120005",
        protocol_version="01.36")
    interface = SimpleNamespace(
        id="local_snapshot", address="127.0.0.1", port=18082,
        token_file="/tmp/unused-token")
    calls = []

    async def fetch_page(_device, _interface, *, start, end, blocks,
                         limit, after):
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)
        calls.append({"limit": limit, "after": after})
        rows = [
            dict(row) for row in observations
            if start_dt <= datetime.fromisoformat(row["recorded_at"]) <= end_dt
            and (after is None or row["raw_block_id"] > after)
        ]
        page = rows[:limit]
        has_more = len(rows) > len(page)
        return {
            "contract": "ari_sofar_local_acquisition_raw_history_v1",
            "device_id": "fixture", "read_only": True,
            "physical_write_capability": False,
            "history_session": "session-60",
            "catalogue_id": "synthetic", "catalogue_version": "1",
            "raw_history_seconds": 3600.0,
            "observations": page,
            "has_more": has_more,
            "next_after": page[-1]["raw_block_id"] if has_more and page else None,
            "retention": {
                "oldest_available_at": observations[0]["recorded_at"],
                "newest_available_at": observations[-1]["recorded_at"],
            },
            "window": {
                "oldest_available_at": observations[0]["recorded_at"],
                "newest_available_at": observations[-1]["recorded_at"],
                "retention_truncated": False,
            },
        }

    async def check():
        results = await asyncio.gather(*[
            history_reconstruction.reconstruct_channel_series(
                device, interface, channel, base, end, fetch_page=fetch_page)
            for channel in (
                "inverter_active_power_l1", "inverter_active_power_l2",
                "inverter_active_power_l3", "inverter_active_power_total")
        ])
        assert sum(len(samples) for samples, _meta in results) == 14400
        assert all(len(samples) == 3600 for samples, _meta in results)
        assert len(calls) == 1
        assert calls[0] == {"limit": 5000, "after": None}
        stats = history_reconstruction.raw_observation_cache().stats()
        assert stats["observations"] == [3600]
        assert all(count <= stats["max_observations"]
                   for count in stats["observations"])
        # Bounded pagination still works when the page limit is lower.
        history_reconstruction.reset_raw_observation_cache()
        calls.clear()
        monkeypatch.setattr(history_reconstruction,
                            "RAW_FETCH_PAGE_LIMIT", 500)
        loaded, metadata = await history_reconstruction.load_raw_block_observations(
            device, interface, "ac", base, end, fetch_page=fetch_page)
        assert len(loaded) == 3600
        assert metadata["cache_complete_window"] is True
        assert metadata["history_session"] == "session-60"
        assert len(calls) == 8
        assert calls[0] == {"limit": 500, "after": None}
        assert all(call["limit"] == 500 for call in calls)

    asyncio.run(check())
