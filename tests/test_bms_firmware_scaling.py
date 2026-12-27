"""Firmware-specific BMS realtime scaling and Labor PCU attribution evidence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from ari_sofar.bms_telemetry import (
    BMS_SCALING_DECODER_VERSION,
    decode_field_value,
    field_metadata,
    raw_integer,
    resolve_profile,
    scale_for_field,
)
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device
from ari_sofar.diagnostics import (
    DiagnosticsJob,
    decode_diagnostic_block,
    load_diagnostic_catalogue,
)
from ari_sofar.local_acquisition.recorder import decode_block_fields
from ari_sofar.web.energy_balance import extract_pcu_modules
from ari_sofar.web.routes import _apply_bms_firmware_scaling
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import FakeClock, FakeReadTransport, _owner

ROOT = Path(__file__).parents[1]
LABOR_RAW = [983, 526, 60, 23, 99, 100, 0, 0]


def _device(firmware, protocol):
    return SimpleNamespace(firmware=firmware, protocol_version=protocol)


def test_verified_firmware_profiles_differ_by_arm_response_builder():
    ari = resolve_profile("V120005", "01.36")
    labor = resolve_profile("V112351", "01.08")
    assert ari["profile"] == "V120005"
    assert labor["profile"] == "V112351"
    assert ari["scaling_status"] == "firmware_verified_static"
    assert labor["scaling_status"] == "firmware_verified_static"
    assert ari["scales"] == {
        "bms_realtime_capacity": 1.0,
        "bms_total_voltage": 0.1,
        "bms_total_current": 0.1,
        "bms_cell_average_temperature": 0.1,
        "bms_soc": 1.0,
        "bms_soh": 1.0,
    }
    assert labor["scales"] == {
        "bms_realtime_capacity": 0.1,
        "bms_total_voltage": 0.1,
        "bms_total_current": 0.01,
        "bms_cell_average_temperature": 1.0,
        "bms_soc": 1.0,
        "bms_soh": 1.0,
    }
    assert ari["capacity_unit_status"] == "unresolved"
    assert labor["current_sign_status"] == "unresolved"
    unknown = resolve_profile(None, None)
    assert unknown["profile"] is None
    assert unknown["scaling_status"] == "documented_default_firmware_unverified"
    assert unknown["scales"]["bms_cell_average_temperature"] == 0.1
    assert unknown["scales"]["bms_total_current"] == 0.1
    # Protocol-only resolution also stays explicit and never invents a profile.
    assert resolve_profile(None, "01.08")["profile"] == "V112351"


def test_labor_raw_words_decode_to_physical_values_with_raw_evidence_preserved():
    assert raw_integer("bms_realtime_capacity", LABOR_RAW) == 983
    assert raw_integer("bms_total_current", LABOR_RAW) == 60
    assert decode_field_value(
        "bms_realtime_capacity", LABOR_RAW, "V112351", "01.08") == pytest.approx(
            98.3)
    assert decode_field_value(
        "bms_total_voltage", LABOR_RAW, "V112351", "01.08") == pytest.approx(
            52.6)
    assert decode_field_value(
        "bms_total_current", LABOR_RAW, "V112351", "01.08") == pytest.approx(
            0.6)
    assert decode_field_value(
        "bms_cell_average_temperature", LABOR_RAW, "V112351", "01.08") == \
        pytest.approx(23.0)
    assert decode_field_value(
        "bms_soc", LABOR_RAW, "V112351", "01.08") == 99
    assert decode_field_value(
        "bms_soh", LABOR_RAW, "V112351", "01.08") == 100
    assert scale_for_field(
        "bms_total_current", "V112351", "01.08") == 0.01
    meta = field_metadata(
        "bms_realtime_capacity", "V112351", "01.08")
    assert meta["firmware_scaling_profile"] == "V112351"
    assert meta["capacity_unit_status"] == "unresolved"
    assert meta["firmware_scale"] == 0.1


def test_diagnostics_decoder_uses_device_firmware_scaling_and_keeps_raw_word():
    job = DiagnosticsJob(load_diagnostic_catalogue(
        ROOT / "registers/sofar_g3_aux_122_candidate6.toml"),
        plan_names=("bms",))
    block = next(block for block in job.plan_by_name["bms"].blocks
                 if block.name == "bms_realtime")
    labor = decode_diagnostic_block(
        block, job.definitions, LABOR_RAW,
        firmware="V112351", protocol_version="01.08")
    fields = labor["fields"]
    assert fields["bms_realtime_capacity"]["value"] == pytest.approx(98.3)
    assert fields["bms_realtime_capacity"]["raw_words"] == [983]
    assert fields["bms_realtime_capacity"]["raw_integer"] == 983
    assert fields["bms_realtime_capacity"]["unit"] == "unresolved"
    assert fields["bms_realtime_capacity"]["unit_status"] == "unresolved"
    assert fields["bms_realtime_capacity"]["firmware_scaling_profile"] == \
        "V112351"
    assert fields["bms_total_current"]["value"] == pytest.approx(0.6)
    assert fields["bms_total_current"]["firmware_scale"] == 0.01
    assert fields["bms_total_current"]["sign_status"] == "unresolved"
    assert fields["bms_cell_average_temperature"]["value"] == \
        pytest.approx(23.0)
    assert fields["bms_cell_average_temperature"]["raw_words"] == [23]
    ari = decode_diagnostic_block(
        block, job.definitions, [96, 530, 6, 70, 97, 100, 0, 0],
        firmware="V120005", protocol_version="01.36")
    ari_fields = ari["fields"]
    assert ari_fields["bms_realtime_capacity"]["value"] == 96
    assert ari_fields["bms_total_current"]["value"] == pytest.approx(0.6)
    assert ari_fields["bms_cell_average_temperature"]["value"] == \
        pytest.approx(7.0)


def test_local_recorder_and_snapshot_projection_apply_firmware_scaling():
    decoded = decode_block_fields(
        "bms_realtime", LABOR_RAW, catalogue_id="sofar_hyd_g3_v06",
        catalogue_version="0.6.0", firmware="V112351",
        protocol_version="01.08")
    by_name = {item["name"]: item for item in decoded}
    assert by_name["bms_realtime_capacity"]["value"] == pytest.approx(98.3)
    assert by_name["bms_realtime_capacity"]["unit"] == "raw"
    assert by_name["bms_realtime_capacity"]["raw_integer"] == 983
    assert by_name["bms_total_current"]["value"] == pytest.approx(0.6)
    assert by_name["bms_cell_average_temperature"]["value"] == \
        pytest.approx(23.0)
    assert by_name["bms_total_current"]["decoder_version"] == \
        BMS_SCALING_DECODER_VERSION

    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        clock = FakeClock()
        transport = FakeReadTransport({
            0x900E: 983, 0x900F: 526, 0x9010: 60, 0x9011: 23,
            0x9012: 99, 0x9013: 100,
        })
        owner, _ = _owner(tmp_path, transport, clock, device_id="inverter_lab")
        try:
            owner.run_cycle()
            history = owner.history(
                start=(clock.base - timedelta(seconds=1)).isoformat(),
                end=(clock.base + timedelta(seconds=2)).isoformat(),
                channels=[
                    "bms_realtime_capacity", "bms_total_current",
                    "bms_cell_average_temperature",
                ],
                limit=100, include_raw=True)
            samples = history["samples"]
            by_name = {item["name"]: item for item in samples}
            capacity = by_name["bms_realtime_capacity"]
            assert capacity["value"] == pytest.approx(98.3)
            assert capacity["unit"] == "raw"
            assert capacity["raw_words"] == [983, 526, 60, 23, 99, 100, 0, 0]
            assert capacity["firmware_scaling_profile"] == "V112351"
            assert by_name["bms_total_current"]["value"] == pytest.approx(0.6)
            assert by_name["bms_total_current"]["firmware_scale"] == 0.01
            assert by_name["bms_cell_average_temperature"]["value"] == \
                pytest.approx(23.0)
            assert owner.config.firmware == "V112351"
            assert owner.config.protocol_version == "01.08"
        finally:
            owner.close()


def test_local_history_route_rescales_legacy_rows_and_preserves_raw_evidence():
    device = _device("V112351", "01.08")
    samples = [
        {
            "name": "bms_total_current", "value": 6.0, "unit": "A",
            "decoder_version": "ari-sofar-diagnostics/0.1.0",
            "block_name": "bms_realtime", "raw_words": list(LABOR_RAW),
            "sequence": 1,
        },
        {
            "name": "bms_cell_average_temperature", "value": 2.3,
            "unit": "°C", "decoder_version": "ari-sofar-diagnostics/0.1.0",
            "block_name": "bms_realtime", "raw_words": list(LABOR_RAW),
            "sequence": 1,
        },
        {
            "name": "bms_realtime_capacity", "value": 983, "unit": "raw",
            "decoder_version": "ari-sofar-diagnostics/0.1.0",
            "block_name": "bms_realtime", "raw_words": list(LABOR_RAW),
            "sequence": 1,
        },
        {
            "name": "bms_total_current", "value": 6.0, "unit": "A",
            "decoder_version": "summary/2", "source": "omarchy_summary",
            "sequence": 2,
        },
        {
            "name": "bms_cell_average_temperature", "value": 2.3,
            "unit": "°C", "decoder_version": "summary/2",
            "source": "omarchy_summary", "bms_scaling_profile": "V112351",
            "sequence": 3,
        },
        {
            "name": "bms_total_current", "value": 0.6, "unit": "A",
            "decoder_version": BMS_SCALING_DECODER_VERSION,
            "sequence": 4,
        },
    ]
    result = _apply_bms_firmware_scaling(device, samples)
    by_key = {(item["sequence"], item["name"]): item for item in result}
    current = by_key[(1, "bms_total_current")]
    assert current["value"] == pytest.approx(0.6)
    assert current["raw_words"] == LABOR_RAW
    assert current["raw_integer"] == 60
    assert current["firmware_scaling_profile"] == "V112351"
    assert current["firmware_scaling_transformation"] == \
        "redecoded_from_preserved_raw_words"
    temperature = by_key[(1, "bms_cell_average_temperature")]
    assert temperature["value"] == pytest.approx(23.0)
    capacity = by_key[(1, "bms_realtime_capacity")]
    assert capacity["value"] == pytest.approx(98.3)
    assert capacity["unit"] == "raw"
    assert capacity["unit_status"] == "unresolved"
    assert capacity["raw_integer"] == 983
    legacy_summary = by_key[(2, "bms_total_current")]
    assert legacy_summary["value"] == pytest.approx(0.6)
    assert legacy_summary["value_before_firmware_scaling"] == 6.0
    assert legacy_summary["firmware_scaling_transformation"] == \
        "rescaled_from_legacy_summary_documented_scale"
    already_scaled = by_key[(3, "bms_cell_average_temperature")]
    assert already_scaled["value"] == pytest.approx(2.3)
    marked = by_key[(4, "bms_total_current")]
    assert marked["value"] == pytest.approx(0.6)
    # ARI V120005 documented scales are already the verified builder scales.
    ari_sample = [{
        "name": "bms_cell_average_temperature", "value": 8.0, "unit": "°C",
        "decoder_version": "summary/2", "source": "omarchy_summary",
    }]
    _apply_bms_firmware_scaling(_device("V120005", "01.36"), ari_sample)
    assert ari_sample[0]["value"] == pytest.approx(8.0)


def _legacy_summary_database(path, *, global_profile=None, rows=()):
    import sqlite3
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE summary_meta(
      key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE summary_rows(
      summary_id INTEGER PRIMARY KEY AUTOINCREMENT,
      device_id TEXT NOT NULL, resolution TEXT NOT NULL,
      bucket_start TEXT NOT NULL, channel TEXT NOT NULL, unit TEXT NOT NULL,
      value REAL, min_value REAL, max_value REAL, first_value REAL,
      last_value REAL, sample_count INTEGER NOT NULL,
      covered_seconds REAL NOT NULL, expected_seconds REAL NOT NULL,
      gap_count INTEGER NOT NULL, quality TEXT NOT NULL, delta_wh REAL,
      first_seen_at TEXT, last_seen_at TEXT,
      UNIQUE(device_id, resolution, bucket_start, channel)
    );
    INSERT INTO summary_meta(key,value) VALUES
      ('schema','ari_sofar_compact_summaries_v1'),
      ('schema_version','2');
    """)
    if global_profile is not None:
        db.execute(
            "INSERT INTO summary_meta(key,value) VALUES('bms_scaling_profile',?)",
            (global_profile,))
    for row in rows:
        if not isinstance(row, dict):
            db.execute("""INSERT INTO summary_rows(
                device_id,resolution,bucket_start,channel,unit,value,
                min_value,max_value,first_value,last_value,sample_count,
                covered_seconds,expected_seconds,gap_count,quality,delta_wh,
                first_seen_at,last_seen_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", row)
            continue
        db.execute("""INSERT INTO summary_rows(
            device_id,resolution,bucket_start,channel,unit,value,
            min_value,max_value,first_value,last_value,sample_count,
            covered_seconds,expected_seconds,gap_count,quality,delta_wh,
            first_seen_at,last_seen_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (row["device_id"], "minute", row["bucket_start"],
             row["channel"], row["unit"], row["value"],
             row.get("min_value"), row.get("max_value"),
             row.get("first_value"), row.get("last_value"),
             int(row.get("sample_count") or 0),
             float(row.get("covered_seconds") or 0.0),
             float(row.get("expected_seconds") or 60.0),
             int(row.get("gap_count") or 0), row.get("quality"),
             row.get("delta_wh"), row.get("first_seen_at"),
             row.get("last_seen_at")))
    db.commit()
    db.close()


def _summary_channel_rows(device_id, bucket, values):
    rows = []
    for channel, value in values.items():
        rows.append({
            "device_id": device_id,
            "bucket_start": bucket,
            "channel": channel,
            "unit": ("raw" if channel == "bms_realtime_capacity" else
                     ("°C" if channel == "bms_cell_average_temperature" else "A")),
            "value": value,
            "min_value": value, "max_value": value,
            "first_value": value, "last_value": value,
            "sample_count": 60, "covered_seconds": 60.0,
            "expected_seconds": 60.0, "gap_count": 0,
            "quality": "complete", "delta_wh": None,
            "first_seen_at": bucket, "last_seen_at": bucket,
            "delta_start_at": bucket, "delta_end_at": bucket,
            "integration_basis": "mean_of_valid_samples_sample_bounds",
            "max_gap_s": 1.0, "quality_details": {"max_gap_s": 1.0},
        })
    return rows


def test_mixed_buggy_summary_history_is_ambiguous_and_new_rows_are_not_double_scaled(
        tmp_path):
    from ari_sofar.local_acquisition.ram_first import SummaryStore

    path = tmp_path / "summaries.sqlite3"
    pre = "2026-12-27T12:42:00+00:00"
    post = "2026-12-27T12:44:00+00:00"
    rows = _summary_channel_rows("inverter_lab", pre, {
        "bms_realtime_capacity": 988.0,
        "bms_cell_average_temperature": 2.4,
        "bms_total_current": -2.85,
    }) + _summary_channel_rows("inverter_lab", post, {
        "bms_realtime_capacity": 98.8,
        "bms_cell_average_temperature": 24.0,
        "bms_total_current": -0.285,
    })
    # bbd982b wrote a global profile marker while old and new scale rows
    # coexisted without per-row provenance.
    _legacy_summary_database(path, global_profile="V112351", rows=rows)
    store = SummaryStore(
        path, device_id="inverter_lab", bms_scaling_profile="V112351")
    try:
        new_bucket = "2026-12-27T12:45:00+00:00"
        store.write_minute(_summary_channel_rows("inverter_lab", new_bucket, {
            "bms_realtime_capacity": 98.8,
            "bms_cell_average_temperature": 24.0,
            "bms_total_current": -0.285,
        }))
        query = store.query(
            start=datetime(2026, 12, 27, 12, 40, tzinfo=timezone.utc),
            end=datetime(2026, 12, 27, 12, 46, tzinfo=timezone.utc),
            channels=["bms_realtime_capacity", "bms_cell_average_temperature",
                      "bms_total_current"],
            limit=100, after=None)
        by_key = {(sample["recorded_at"], sample["name"]): sample
                  for sample in query["samples"]}
        for name in ("bms_realtime_capacity", "bms_cell_average_temperature",
                     "bms_total_current"):
            for bucket in (pre, post):
                sample = by_key[(bucket, name)]
                assert sample["bms_scaling_ambiguous"] is True
                assert sample["bms_scaling_provenance"].startswith("ambiguous")
                assert sample["bms_scaling_profile"] is None
            fresh = by_key[(new_bucket, name)]
            assert fresh["bms_scaling_ambiguous"] is False
            assert fresh["bms_scaling_profile"] == "V112351"
            assert fresh["bms_scaling_provenance"] == "firmware_verified_static"

        # Original stored evidence is not rewritten by migration/query.
        stored = {
            (row["bucket_start"], row["channel"]): row["value"]
            for row in store.db.execute(
                "SELECT bucket_start, channel, value FROM summary_rows")
        }
        assert stored[(pre, "bms_realtime_capacity")] == pytest.approx(988.0)
        assert stored[(post, "bms_total_current")] == pytest.approx(-0.285)
        hour_row = store.db.execute(
            """SELECT bms_scaling_profile, bms_scaling_provenance
               FROM summary_rows WHERE resolution='hour' AND channel=?
                 AND bucket_start='2026-12-27T12:00:00+00:00'""",
            ("bms_realtime_capacity",)).fetchone()
        assert hour_row["bms_scaling_profile"] is None
        assert hour_row["bms_scaling_provenance"] == \
            "ambiguous_mixed_scaling_provenance"

        samples = query["samples"]
        _apply_bms_firmware_scaling(_device("V112351", "01.08"), samples)
        by_key = {(sample["recorded_at"], sample["name"]): sample
                  for sample in samples}
        legacy = by_key[(pre, "bms_realtime_capacity")]
        legacy_new = by_key[(post, "bms_realtime_capacity")]
        fresh = by_key[(new_bucket, "bms_realtime_capacity")]
        for sample, stored_value in ((legacy, 988.0), (legacy_new, 98.8)):
            assert sample["value"] is None
            assert sample["value_before_firmware_scaling"] == pytest.approx(
                stored_value)
            assert sample["firmware_scaling_ambiguous"] is True
            assert sample["firmware_scaling_status"] == \
                "ambiguous_historical_scaling"
            assert sample["quality"] == "scaling_ambiguous"
        assert fresh["value"] == pytest.approx(98.8)
        assert "value_before_firmware_scaling" not in fresh
        # Repeated boundary processing must not overwrite original evidence or
        # double-scale the already firmware-scaled row.
        _apply_bms_firmware_scaling(_device("V112351", "01.08"), samples)
        assert by_key[(pre, "bms_realtime_capacity")]["value_before_firmware_scaling"] == \
            pytest.approx(988.0)
        assert fresh["value"] == pytest.approx(98.8)
        assert fresh["firmware_scaling_profile"] == "V112351"

        # A new row colliding with ambiguous historical data is refused as a
        # mixed-provenance conflict rather than averaged into false evidence.
        store.write_minute(_summary_channel_rows("inverter_lab", pre, {
            "bms_realtime_capacity": 98.8,
        }))
        conflict = store.db.execute(
            """SELECT value, quality, bms_scaling_profile,
                      bms_scaling_provenance, quality_details
               FROM summary_rows WHERE bucket_start=? AND channel=?
                 AND resolution='minute'""",
            (pre, "bms_realtime_capacity")).fetchone()
        assert conflict["value"] == pytest.approx(988.0)
        assert conflict["quality"] == "integrity_conflict"
        assert conflict["bms_scaling_profile"] is None
        assert conflict["bms_scaling_provenance"] == \
            "ambiguous_mixed_scaling_provenance"
        assert "mixed_bms_scaling_provenance" in conflict["quality_details"]
    finally:
        store.close()


def test_legacy_generation_rescales_once_and_ari_remains_unaffected(tmp_path):
    from ari_sofar.local_acquisition.ram_first import SummaryStore

    labor_path = tmp_path / "labor.sqlite3"
    labor_bucket = "2026-12-27T12:42:00+00:00"
    _legacy_summary_database(
        labor_path, rows=_summary_channel_rows("inverter_lab", labor_bucket, {
            "bms_realtime_capacity": 988.0,
            "bms_cell_average_temperature": 2.4,
            "bms_total_current": -2.85,
        }))
    labor = SummaryStore(
        labor_path, device_id="inverter_lab", bms_scaling_profile="V112351")
    try:
        samples = labor.query(
            start=datetime(2026, 12, 27, 12, 40, tzinfo=timezone.utc),
            end=datetime(2026, 12, 27, 12, 46, tzinfo=timezone.utc),
            channels=["bms_realtime_capacity", "bms_cell_average_temperature",
                      "bms_total_current"],
            limit=100, after=None)["samples"]
        for sample in samples:
            assert sample["bms_scaling_ambiguous"] is False
            assert sample["bms_scaling_profile"] == "documented_baseline"
            assert sample["bms_scaling_provenance"] == \
                "legacy_documented_baseline"
        _apply_bms_firmware_scaling(_device("V112351", "01.08"), samples)
        by_name = {sample["name"]: sample for sample in samples}
        assert by_name["bms_realtime_capacity"]["value"] == pytest.approx(98.8)
        assert by_name["bms_realtime_capacity"]["value_before_firmware_scaling"] == \
            pytest.approx(988.0)
        assert by_name["bms_cell_average_temperature"]["value"] == \
            pytest.approx(24.0)
        assert by_name["bms_total_current"]["value"] == pytest.approx(-0.285)
        _apply_bms_firmware_scaling(_device("V112351", "01.08"), samples)
        assert by_name["bms_realtime_capacity"]["value"] == pytest.approx(98.8)
        with labor.db:
            stored = dict(labor.db.execute(
                """SELECT channel, value FROM summary_rows
                   WHERE device_id='inverter_lab' AND bucket_start=?""",
                (labor_bucket,)).fetchall())
        assert stored["bms_realtime_capacity"] == pytest.approx(988.0)
        assert stored["bms_cell_average_temperature"] == pytest.approx(2.4)
    finally:
        labor.close()

    ari_path = tmp_path / "ari.sqlite3"
    ari_bucket = "2026-12-27T12:42:00+00:00"
    _legacy_summary_database(
        ari_path, rows=_summary_channel_rows("inverter_home", ari_bucket, {
            "bms_realtime_capacity": 75.0,
            "bms_cell_average_temperature": 8.0,
            "bms_total_current": 0.1,
        }))
    ari = SummaryStore(
        ari_path, device_id="inverter_home", bms_scaling_profile="V120005")
    try:
        samples = ari.query(
            start=datetime(2026, 12, 27, 12, 40, tzinfo=timezone.utc),
            end=datetime(2026, 12, 27, 12, 46, tzinfo=timezone.utc),
            channels=["bms_realtime_capacity", "bms_cell_average_temperature",
                      "bms_total_current"],
            limit=100, after=None)["samples"]
        _apply_bms_firmware_scaling(_device("V120005", "01.36"), samples)
        by_name = {sample["name"]: sample for sample in samples}
        assert by_name["bms_realtime_capacity"]["value"] == pytest.approx(75.0)
        assert by_name["bms_cell_average_temperature"]["value"] == \
            pytest.approx(8.0)
        assert by_name["bms_total_current"]["value"] == pytest.approx(0.1)
        assert all(sample.get("firmware_scaling_ambiguous") is not True
                   for sample in samples)
        _apply_bms_firmware_scaling(_device("V120005", "01.36"), samples)
        assert by_name["bms_realtime_capacity"]["value"] == pytest.approx(75.0)
    finally:
        ari.close()


def test_energy_balance_uses_persistent_selected_pcu_identity_for_labor():
    now = datetime(2026, 12, 27, 9, 50, tzinfo=timezone.utc)
    stamp = (now - timedelta(seconds=5)).isoformat()

    def measurement(name, value, unit):
        return {
            "name": name, "value": value, "unit": unit,
            "response_received_at": stamp, "recorded_at": stamp,
            "request_started_at": stamp,
            "communication_outcome": "success", "decode_outcome": "success",
            "fresh": True, "semantic_status": "documented_unverified",
        }

    latest = {"measurements": [
        measurement("pcu_selector", 1, "code"),
        measurement("pcu_selected_lv_voltage_v", 52.6, "V"),
        measurement("pcu_selected_lv_current_a", 0.5, "A"),
        measurement("pcu_selected_lv_power_w", 30.0, "W"),
    ]}
    selector_check = {
        "consistent": True, "before_raw": [1], "after_raw": [1],
        "attribution": "verified", "identity_verified": True,
        "identity_checked": True, "identity_module_id": 1,
        "identity_serial_ascii": "SYNTH-LABOR-PCU-1",
        "identity_source": "pcu_selected_identity_last_verified",
        "withheld_reason": None,
        "identity": {
            "verified": True, "module_id": 1,
            "serial_ascii": "SYNTH-LABOR-PCU-1",
        },
    }
    snapshot = {"blocks": {
        "pcu_selector": {
            "name": "pcu_selector", "address": 0x6044, "count": 1,
            "outcome": "success", "fresh": True, "raw_words": [1],
            "selector_check": selector_check,
            "response_received_at": stamp,
        },
    }}
    modules = extract_pcu_modules(snapshot, latest, now)
    module = modules[1]
    assert module["identity_verified"] is True
    assert module["serial_ascii"] == "SYNTH-LABOR-PCU-1"
    assert module["attribution_withheld"] is False
    assert module["attribution_reason"] is None
    assert module["fresh"] is True
    assert module["low_side_power_w"]["value"] == pytest.approx(30.0)
    assert module["calculated_lv_vi_w"]["value"] == pytest.approx(26.3)
