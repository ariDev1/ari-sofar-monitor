"""Phase 10 API performance, conditional request and bounded cache regressions."""
from __future__ import annotations

import asyncio
import json
import statistics
import time
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from test_commissioning_baseline import _control_service


def test_control_summary_compact_dynamic_and_conditional(tmp_path):
    app, home, db, manager, gateway, auth = _control_service(tmp_path)

    from pathlib import Path
    Path(auth).unlink(missing_ok=True)

    async def run():
        async with TestClient(TestServer(app)) as client:
            base = f"/api/v1/ems/devices/{home.id}/control"
            full_response = await client.get(base)
            assert full_response.status == 200
            full_body = await full_response.read()
            full = json.loads(full_body)
            assert "parameters" in full and "control_capabilities" in full

            summary_response = await client.get(base + "?view=summary")
            assert summary_response.status == 200
            summary_body = await summary_response.read()
            summary = json.loads(summary_body)
            assert len(summary_body) <= 100 * 1024
            assert len(summary_body) < len(full_body) * 0.1
            assert summary["summary"] is True
            assert summary["device_id"] == home.id
            for key in ("ac_power_regulation", "capabilities",
                        "control_capabilities", "firmware_semantics",
                        "control_function_inventory", "command_readiness",
                        "recent_events"):
                assert key not in summary, key
            for key in ("parameters", "remote_power_control",
                        "feed_in_limit_control", "remote_on_off_control",
                        "peak_shaving_control"):
                assert key in summary, key
            manual = summary["manual_research"]
            for key in ("authorization", "command_budget",
                        "command_permission", "latest_command",
                        "operator_status", "restoration", "live"):
                assert key in manual, key
            for key in ("authorization_setup", "control_capabilities",
                        "experimental_policy_info"):
                assert key not in manual, key
            for key in ("session_active", "physical_write_authorized",
                        "physical_control_locked", "live", "live_summary",
                        "readiness"):
                assert key in summary, key
            assert manual["live"]["normalized"]

            etag = summary_response.headers.get("ETag")
            assert etag
            assert any(value in summary_response.headers.get("Cache-Control", "") for value in ("no-cache", "no-store"))
            not_modified = await client.get(
                base + "?view=summary", headers={"If-None-Match": etag})
            assert not_modified.status == 304
            assert await not_modified.read() == b""

            started = await client.post(
                base + "/session",
                json={"operator": "phase10", "experiment_id": "performance"})
            started_data = await started.json()
            assert started_data["request_status"] == "success", str(started_data)[:500]
            changed = await client.get(
                base + "?view=summary", headers={"If-None-Match": etag})
            assert changed.status == 200
            changed_body = await changed.read()
            changed_data = json.loads(changed_body)
            assert changed_data["session_active"] is True
            assert changed_data["session"]["session_id"]
            assert changed.headers.get("ETag") != etag
            assert len(changed_body) <= 100 * 1024
            assert "physical_write_authorized" in changed_data["manual_research"]

            invalidation = await client.get(base + "?view=invalid")
            assert invalidation.status == 400

            latencies = []
            for _ in range(8):
                started = time.perf_counter()
                response = await client.get(base + "?view=summary")
                assert response.status == 200
                await response.read()
                latencies.append(time.perf_counter() - started)
            ordered = sorted(latencies)
            p95 = ordered[min(len(ordered) - 1, round((len(ordered) - 1) * 0.95))]
            assert p95 <= 0.200, f"summary p95 {p95:.3f}s exceeds 200ms"

    asyncio.run(run())


def test_control_summary_gzip_transfer_bounded(tmp_path):
    app, home, db, manager, gateway, auth = _control_service(tmp_path)

    async def run():
        async with TestClient(TestServer(app)) as client:
            base = f"/api/v1/ems/devices/{home.id}/control?view=summary"
            plain = await client.get(base)
            plain_body = await plain.read()
            compressed = await client.get(
                base, headers={"Accept-Encoding": "gzip"})
            assert compressed.status == 200
            compressed_body = await compressed.read()
            # aiohttp transparently decompresses on the client; the encoded
            # response must still carry the gzip marker and valid JSON.
            assert compressed.headers.get("Content-Encoding") == "gzip"
            assert json.loads(compressed_body)["summary"] is True
            assert len(plain_body) <= 100 * 1024

    asyncio.run(run())


def test_diagnostic_plan_identity_lookups_stay_indexed(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import sqlite3

    from ari_sofar.storage import Store
    from ari_sofar.web import queries as queries_module
    from ari_sofar.web.queries import EvidenceQueries

    path = tmp_path / "diagnostics.sqlite"
    Store(path).close()
    device_id = "inverter_perf"
    base = datetime.now(timezone.utc) + timedelta(seconds=60)
    stamp = lambda offset: (base - timedelta(seconds=offset)).isoformat()
    db = sqlite3.connect(path)
    with db:
        for index in range(400):
            snapshot_id = f"old-{index:04d}"
            db.execute(
                """INSERT INTO auxiliary_snapshots(snapshot_id,device_id,kind,
                   started_at,completed_at,catalogue_id,catalogue_version,
                   decoder_version,compatibility_status,discovery_status)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id, device_id, "diagnostics_fault_status",
                 stamp(1000 + index), stamp(1000 + index),
                 "sofar_g3_aux_122_research", "0.5.0-candidate6",
                 "ari-sofar-diagnostics/0.1.0", "documented_unverified",
                 "completed"))
            cursor = db.execute(
                """INSERT INTO auxiliary_blocks(snapshot_id,parameter_id,
                   start_address,register_count,request_started_at,
                   response_received_at,latency_ms,outcome,raw_words_json,
                   decode_outcome)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id, f"unrelated_{index:04d}", 0, 4, stamp(1000 + index),
                 stamp(1000 + index), 1.0, "success", "[0,0,0,0]", "success"))
            db.execute(
                """INSERT INTO auxiliary_values(block_id,value_json,unit,
                   semantic_status,definition_source,decoder_version)
                   VALUES(?,?,?,?,?,?)""",
                (cursor.lastrowid,
                 json.dumps({"plan_block_name": f"other_{index:04d}",
                             "fields": {"x": {"value": index}},
                             "pad": "x" * 2048}),
                 "diagnostic_block", "documented_unverified", "synthetic",
                 "ari-sofar-diagnostics/0.1.0"))

        for snapshot_id, kind, parameter_id, address, count, raw_words, value in (
                ("latest-fault", "diagnostics_fault_status",
                 "fault_words_1_18_0405", 0x0405, 12, [0] * 12,
                 {"plan_block_name": "fault_words_1_18",
                  "fields": {"fault_word_1": {"value": 1, "raw_words": [0]}}}),
                ("latest-fault", "diagnostics_fault_status",
                 "legacy_alias", 0, 1, [0],
                 {"plan_block_name": "fault_words_19_30",
                  "fields": {"fault_word_19": {"value": 2, "raw_words": [0]}}}),
                ("latest-bms", "diagnostics_bms",
                 "legacy_bms_alias", 0, 2, [0, 0],
                 {"plan_block_name": "bms_alarms",
                  "fields": {"bms_alarms": {"value": 0, "raw_words": [0, 0]}}})):
            if snapshot_id.startswith("latest-"):
                exists = db.execute(
                    "SELECT 1 FROM auxiliary_snapshots WHERE snapshot_id=?",
                    (snapshot_id,)).fetchone()
                if not exists:
                    db.execute(
                        """INSERT INTO auxiliary_snapshots(snapshot_id,device_id,
                           kind,started_at,completed_at,catalogue_id,
                           catalogue_version,decoder_version,
                           compatibility_status,discovery_status)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (snapshot_id, device_id, kind, stamp(10), stamp(10),
                         "sofar_g3_aux_122_research", "0.5.0-candidate6",
                         "ari-sofar-diagnostics/0.1.0", "documented_unverified",
                         "completed"))
            cursor = db.execute(
                """INSERT INTO auxiliary_blocks(snapshot_id,parameter_id,
                   start_address,register_count,request_started_at,
                   response_received_at,latency_ms,outcome,raw_words_json,
                   decode_outcome)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id, parameter_id, address, count, stamp(10), stamp(10),
                 1.0, "success", json.dumps(raw_words), "success"))
            db.execute(
                """INSERT INTO auxiliary_values(block_id,value_json,unit,
                   semantic_status,definition_source,decoder_version)
                   VALUES(?,?,?,?,?,?)""",
                (cursor.lastrowid, json.dumps(value), "diagnostic_block",
                 "documented_unverified", "synthetic",
                 "ari-sofar-diagnostics/0.1.0"))
    db.close()

    progress = {"calls": 0}
    original_open = queries_module.open_sqlite_readonly

    def measured_open(*args, **kwargs):
        connection = original_open(*args, **kwargs)

        def tick():
            progress["calls"] += 1
            return 0

        connection.set_progress_handler(tick, 1000)
        return connection

    monkeypatch.setattr(queries_module, "open_sqlite_readonly", measured_open)
    result = EvidenceQueries(path).extended_diagnostics(device_id)
    observations = result["plans"]["fault_status"]["latest_field_observations"]
    assert observations["fault_words_1_18"]["parameter_id"] == \
        "fault_words_1_18_0405"
    assert observations["fault_words_1_18"]["plan_block_name"] == \
        "fault_words_1_18"
    assert observations["fault_words_19_30"]["parameter_id"] == "legacy_alias"
    assert observations["fault_words_19_30"]["plan_block_name"] == \
        "fault_words_19_30"
    assert result["bms_status"]["sources_available"]["bms_alarms"] is True
    assert result["bms_status"]["alarm_observed_at"] == stamp(10)
    # 400 unrelated multi-KB values exist only in history; a full JSON scan per
    # parameter/device request would execute many thousands of VM steps.
    assert progress["calls"] < 150, progress["calls"]


def test_firmware_semantics_cache_is_bounded_and_copy_safe():
    from ari_sofar.control import firmware_semantics as module
    device = NS(firmware="V120005", protocol_version="01.36")
    first = module.firmware_semantics_summary(device)
    first["mutated"] = True
    second = module.firmware_semantics_summary(device)
    assert "mutated" not in second
    assert second["profile_id"] == module.firmware_semantics_summary(device)["profile_id"]
    for index in range(module._FIRMWARE_SUMMARY_CACHE_LIMIT + 8):
        module.firmware_semantics_summary(
            NS(firmware=f"V{index:06d}", protocol_version=f"01.{index:02d}"))
    assert len(module._FIRMWARE_SUMMARY_CACHE) <= module._FIRMWARE_SUMMARY_CACHE_LIMIT
