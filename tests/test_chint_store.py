import sqlite3

import pytest

from ari_sofar.chint.ingest import ingest_capture
from ari_sofar.chint.read import MeterReadQueries
from ari_sofar.chint.registry import MeterSource
from ari_sofar.chint.store import MeterStore


def test_ingest_persists_raw_frames_before_decoded_observations(chint_demo):
    db = sqlite3.connect(chint_demo.meter_db)
    frames = db.execute("SELECT count(*) FROM frames").fetchone()[0]
    exchanges = db.execute("SELECT count(*) FROM exchanges").fetchone()[0]
    observations = db.execute("SELECT count(*) FROM observations").fetchone()[0]
    db.close()
    assert frames > 0 and exchanges > 0 and observations > 0
    assert chint_demo.ingest["chint_home_synthetic"]["observations"] == observations - \
        chint_demo.ingest["chint_lab_synthetic"]["observations"]


def test_ingest_records_crc_exception_timeout_partial_and_duplicate(chint_demo):
    diagnostics = chint_demo.ingest["chint_home_synthetic"]["diagnostics"]
    assert diagnostics["crc_errors"] == 1
    assert diagnostics["exceptions"] == 1
    assert diagnostics["timeouts"] == 1
    assert diagnostics["partial_frames"] == 1
    assert diagnostics["duplicates"] == 1
    assert diagnostics["passive_receive_only"] is True
    assert diagnostics["transmit_capability"] == "absent"


def test_every_observation_retains_raw_words_and_source_identity(chint_demo):
    queries = MeterReadQueries(chint_demo.meter_db)
    latest = queries.latest(chint_demo.home.meter_id, chint_demo.catalogue)
    assert latest["synthetic"] is True
    assert latest["source_labels"] == ["synthetic_fixture"]
    for observation in latest["observations"]:
        assert observation["raw_words"]
        assert observation["raw_address"] >= 0
        assert observation["catalogue_id"] == chint_demo.catalogue.id
        assert observation["catalogue_version"] == chint_demo.catalogue.version
        assert observation["decoder_version"].startswith("ari-sofar-chint-decoder/")
        assert observation["eligibility"] == "not_calculation_eligible"
        assert observation["validation_status"] == "unvalidated"
        assert observation["source_label"] == "synthetic_fixture"


def test_missing_registers_are_not_fabricated(chint_demo):
    queries = MeterReadQueries(chint_demo.meter_db)
    latest = queries.latest(chint_demo.home.meter_id, chint_demo.catalogue)
    names = {observation["register_id"] for observation in latest["observations"]}
    # The synthetic capture does not contain Q2/Q3/Q4 reactive energy.
    assert "reactive_energy_q2" not in names
    assert "reactive_energy_q3" not in names
    assert "reactive_energy_q4" not in names
    diagnostics = latest["latest_session"]["diagnostics"]
    assert "reactive_energy_q2" in diagnostics["missing_register_ids"]


def test_primary_values_are_candidates_only(chint_demo):
    queries = MeterReadQueries(chint_demo.meter_db)
    latest = queries.latest(chint_demo.home.meter_id, chint_demo.catalogue)
    statuses = {observation["primary_status"] for observation in latest["observations"]}
    assert "candidate_from_observed_ratios_unvalidated" in statuses
    assert all(observation["eligibility"] == "not_calculation_eligible"
               for observation in latest["observations"])
    voltage = next(o for o in latest["observations"]
                   if o["register_id"] == "grid_voltage_ua")
    # Fixture UrAt = 10 (decoded 1.0), so the unvalidated primary candidate
    # equals the secondary value; the fixed scale is not applied twice.
    assert voltage["value_primary"] == pytest.approx(voltage["value_secondary"])


def test_history_returns_exact_points_and_no_interpolation(chint_demo):
    queries = MeterReadQueries(chint_demo.meter_db)
    history = queries.history(chint_demo.home.meter_id, "grid_active_power_total",
                              "2026-12-13T05:59:00+00:00",
                              "2026-12-13T06:01:00+00:00", 100)
    values = [sample["value_secondary"] for sample in history["samples"]]
    assert len(values) == 5  # one response was CRC-corrupted and never decoded
    assert all(sample["raw_words"] for sample in history["samples"])
    assert history["note"].startswith("Exact stored CHINT observations")


def test_source_identity_change_is_refused(chint_demo, tmp_path):
    store = MeterStore(tmp_path / "identity.sqlite")
    store.ensure_source(chint_demo.home, chint_demo.catalogue)
    changed = MeterSource(**{**chint_demo.home.__dict__, "model": "DTSU666-CT"})
    with pytest.raises(ValueError):
        store.ensure_source(changed, chint_demo.catalogue)
    store.close()


def test_history_pagination_never_skips_or_repeats_observations(chint_demo):
    queries = MeterReadQueries(chint_demo.meter_db)
    start, end = "2026-12-13T05:59:00+00:00", "2026-12-13T06:01:00+00:00"
    complete = queries.history(
        chint_demo.home.meter_id, "grid_active_power_total", start, end, 1000)
    expected = [sample["observation_id"] for sample in complete["samples"]]
    assert len(expected) >= 5

    backward = []
    cursor = None
    while True:
        page = queries.history(
            chint_demo.home.meter_id, "grid_active_power_total", start, end,
            2, cursor=cursor)
        ids = [sample["observation_id"] for sample in page["samples"]]
        assert ids == sorted(ids)
        backward.extend(ids)
        if page["complete"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"] is not None
        cursor = page["next_cursor"]
    assert sorted(backward) == expected
    assert len(backward) == len(set(backward))

    forward = []
    cursor = 0
    while True:
        page = queries.history(
            chint_demo.home.meter_id, "grid_active_power_total", start, end,
            2, cursor=cursor, after=True)
        forward.extend(sample["observation_id"] for sample in page["samples"])
        if page["complete"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"] is not None
        cursor = page["next_cursor"]
    assert forward == expected
    assert len(forward) == len(set(forward))


def test_synthetic_and_passive_sessions_keep_distinct_labels(chint_demo, tmp_path):
    store = MeterStore(tmp_path / "labels.sqlite")
    records = [
        {"observed_at": "2026-12-13T10:00:00+00:00", "direction": "request",
         "hex": "01 03 20 06 00 06 C5 3A"},
    ]
    result = ingest_capture(store, chint_demo.home, chint_demo.catalogue, records,
                            mode="offline_replay", source_label="passive_capture")
    assert result["diagnostics"]["synthetic"] is False
    assert result["source_label"] == "passive_capture"
    with pytest.raises(ValueError, match="already exists"):
        ingest_capture(store, chint_demo.home, chint_demo.catalogue, records,
                       mode="offline_replay", source_label="passive_capture")
    store.close()
