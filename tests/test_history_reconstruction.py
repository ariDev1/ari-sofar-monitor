"""Focused synthetic tests for summary metadata and raw-block reconstruction."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import CommunicationInterface, Device, Settings
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.client import SnapshotClient, SnapshotClientError
from ari_sofar.local_acquisition.ram_first import SummaryStore
from ari_sofar.reconstruction import (
    MISSING_AC_FIELDS, reconstruct_series,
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
