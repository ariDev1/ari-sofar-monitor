"""Stored diagnostic history: field allowlist, provenance and no synthesis."""
import asyncio
from datetime import datetime, timedelta, timezone
import json

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.diagnostics import HISTORY_FIELDS
from ari_sofar.diagnostics import PLANS
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries

ROOT = load_settings.__globals__["Path"](__file__).parents[1]
CAT = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
BASE = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)


def store_diagnostic_snapshot(store, *, kind, started, completed=None, status=None,
                              blocks=()):
    snapshot_id = f"snap-{kind}-{started.timestamp()}"
    store.begin_auxiliary(snapshot_id, DEVICE.id, kind, started.isoformat(),
                          "sofar_g3_aux_122_research", "0.5.0-candidate6",
                          "ari-sofar-diagnostics/0.1.0", status="in_progress")
    for parameter_id, address, count, words, outcome, value in blocks:
        block_id = store.add_auxiliary_block(
            snapshot_id, parameter_id,
            BlockResult(parameter_id, address, count, started,
                        started if outcome == "success" else None, 1,
                        tuple(words) if words is not None else None, outcome))
        if value is not None:
            store.add_auxiliary_value(block_id, value, "diagnostic_block", None,
                                      "documented_unverified", "synthetic",
                                      "ari-sofar-diagnostics/0.1.0")
    if completed is not None:
        store.finish_auxiliary(snapshot_id, completed.isoformat(),
                               status=status or "completed")
    return snapshot_id


def bms_value(soc=91, capacity=910):
    return {"block": "bms_realtime", "address": 0x900E, "count": 8, "kind": "bms",
            "fields": {
                "bms_realtime_capacity": {
                    "parameter_id": "bms_realtime_capacity", "address": 0x900E,
                    "value": capacity, "unit": "%", "raw_words": [capacity], "scale": 1,
                    "data_type": "U16", "semantic_status": "documented_unverified"},
                "bms_soc": {
                    "parameter_id": "bms_soc", "address": 0x9012, "value": soc,
                    "unit": "%", "raw_words": [soc], "scale": 1, "data_type": "U16",
                    "semantic_status": "documented_unverified"}}}


def energy_value():
    return {"block": "energy_statistics", "address": 0x0684, "count": 24, "kind": "energy",
            "fields": {"pv_energy_today": {
                "parameter_id": "pv_energy_today", "address": 0x0684, "value": 1.23,
                "unit": "kWh", "raw_words": [0, 123], "scale": 0.01, "data_type": "U32",
                "semantic_status": "documented_unverified"}}}


def build(tmp_path):
    database = tmp_path / "diagnostic-history.sqlite"
    store = Store(database)
    for index in range(3):
        at = BASE + timedelta(seconds=300 * index)
        store_diagnostic_snapshot(
            store, kind="diagnostics_bms", started=at, completed=at,
            blocks=[("bms_realtime", 0x900E, 8, (910, 525, 0, 22, 91, 100, 0, 0),
                     "success", bms_value(soc=91 + index, capacity=910 + index))])
    # A failed attempt must not appear as a point.
    store_diagnostic_snapshot(
        store, kind="diagnostics_bms", started=BASE + timedelta(seconds=900),
        completed=BASE + timedelta(seconds=901), status="partial",
        blocks=[("bms_realtime", 0x900E, 8, None, "communication_error", None)])
    store_diagnostic_snapshot(
        store, kind="diagnostics_energy", started=BASE, completed=BASE,
        blocks=[("energy_statistics", 0x0684, 24,
                 (0, 0, 0, 123) + (0,) * 20, "success", energy_value())])
    store.close()
    return EvidenceQueries(str(database)), database


def test_history_fields_are_derived_from_the_reviewed_plans():
    for plan in PLANS:
        kind = f"diagnostics_{plan.name}"
        assert kind in HISTORY_FIELDS
        expected = {field for block in plan.blocks for field in block.definition_ids}
        assert set(HISTORY_FIELDS[kind]) == expected
    assert "bms_soc" in HISTORY_FIELDS["diagnostics_bms"]
    assert "pv_energy_today" in HISTORY_FIELDS["diagnostics_energy"]
    assert not any(field.startswith("fault_word") for field in
                   HISTORY_FIELDS.get("diagnostics_internal", ()))


def test_diagnostic_history_returns_exact_evidence(tmp_path):
    queries, _ = build(tmp_path)
    result = queries.diagnostic_history(DEVICE.id, "diagnostics_bms", "bms_soc",
                                        BASE.isoformat(),
                                        (BASE + timedelta(hours=1)).isoformat())
    assert result["count"] == 3
    assert result["unit"] == "%"
    assert result["interval_s"] == 300
    first = result["points"][0]
    assert first["observed_at"] == BASE.isoformat()
    assert first["value"] == 91
    assert first["raw_words"] == [91]
    assert first["address"] == 0x9012
    assert first["snapshot_status"] == "completed"
    assert first["catalogue"] == "sofar_g3_aux_122_research@0.5.0-candidate6"
    assert first["decoder_version"] == "ari-sofar-diagnostics/0.1.0"
    assert [point["value"] for point in result["points"]] == [91, 92, 93]
    # No point is synthesized for the failed or missing interval.
    assert result["points"][-1]["observed_at"] == (BASE + timedelta(seconds=600)).isoformat()


def test_diagnostic_history_keeps_counter_raw_words(tmp_path):
    queries, _ = build(tmp_path)
    result = queries.diagnostic_history(DEVICE.id, "diagnostics_energy", "pv_energy_today",
                                        BASE.isoformat(),
                                        (BASE + timedelta(hours=1)).isoformat())
    assert result["count"] == 1
    point = result["points"][0]
    assert point["value"] == 1.23 and point["unit"] == "kWh"
    assert point["raw_words"] == [0, 123] and point["scale"] == 0.01
    assert point["data_type"] == "U32"


def test_diagnostic_history_unknown_field_is_rejected(tmp_path):
    settings_database, database = build(tmp_path)
    settings = Settings(str(database), "", (DEVICE,))

    async def check():
        app = create_app(settings, {DEVICE.id: CAT}, database, start_workers=False)
        async with TestClient(TestServer(app)) as client:
            base = f"/api/v1/devices/{DEVICE.id}/diagnostic-history"
            start = BASE.isoformat()
            end = (BASE + timedelta(minutes=30)).isoformat()
            ok = await client.get(base, params={"kind": "diagnostics_bms",
                                                "field": "bms_soc",
                                                "start": start, "end": end})
            assert ok.status == 200
            payload = await ok.json()
            assert payload["count"] == 3
            for kind, field in (("diagnostics_bms", "not_a_field"),
                                ("diagnostics_unknown", "bms_soc"),
                                ("diagnostics_bms", "../fields/bms_soc")):
                response = await client.get(base, params={"kind": kind, "field": field,
                                                          "start": start, "end": end})
                assert response.status == 400, (kind, field)
            too_long = await client.get(
                base, params={"kind": "diagnostics_bms", "field": "bms_soc",
                              "start": (BASE - timedelta(hours=2)).isoformat(),
                              "end": end})
            assert too_long.status == 400

    asyncio.run(check())
