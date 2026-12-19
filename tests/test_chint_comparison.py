import pytest

from ari_sofar.chint.comparison import _pair, compare


def test_comparison_pairing_is_one_to_one_and_nearest_first():
    meter_rows = [
        {"observed_at": "2026-01-01T00:00:00+00:00", "value": "A"},
        {"observed_at": "2026-01-01T00:00:00.10+00:00", "value": "B"},
    ]
    inverter_rows = [
        {"observed_at": "2025-12-31T23:59:59.94+00:00", "value": "X"},
        {"observed_at": "2026-01-01T00:00:00.09+00:00", "value": "Y"},
    ]
    pairs, unused = _pair(meter_rows, inverter_rows, 0.5)
    assert len(pairs) == 2
    assert len({id(pair[1]) for pair in pairs}) == 2
    assert [(meter["value"], inverter["value"]) for meter, inverter, _ in pairs] == [
        ("A", "X"), ("B", "Y")]
    assert unused == 0

    # Without a second counterpart, only the globally nearest candidate is
    # paired; the other meter observation remains explicitly unmatched.
    only_one, unused = _pair(meter_rows, inverter_rows[:1], 0.5)
    assert len(only_one) == 1 and only_one[0][0]["value"] == "A"
    assert unused == 0


def test_comparison_pairs_independent_sources_without_simultaneity(chint_demo):
    result = compare(chint_demo.meter_db, chint_demo.inverter_db,
                     chint_demo.home.meter_id, "inverter_home",
                     chint_demo.catalogue, "2026-12-13T05:59:00+00:00",
                     "2026-12-13T06:01:00+00:00", tolerance_s=2.0)
    assert result["simultaneity"] == "not_assumed"
    assert result["synthetic"] is True
    assert result["source_labels"] == ["synthetic_fixture"]
    assert result["phase_mapping"] == {"meter_a": "inverter_l1",
                                       "meter_b": "inverter_l2",
                                       "meter_c": "inverter_l3"}
    rows = {row["meter"]: row for row in result["comparisons"]}
    voltage = rows["grid_voltage_ua"]
    assert voltage["status"] == "compared"
    assert voltage["paired"] > 0
    assert voltage["alignment"]["simultaneous"] is False
    assert voltage["difference"]["median"] == pytest.approx(-0.2, abs=0.1)
    assert all(pair["meter_observed_at"] != pair["inverter_observed_at"]
               for pair in voltage["sample_pairs"])


def test_comparison_preserves_missing_and_stale_coverage(chint_demo):
    # A narrow window that excludes most stored samples must report missing
    # coverage, not interpolate or invent a counterpart.
    result = compare(chint_demo.meter_db, chint_demo.inverter_db,
                     chint_demo.home.meter_id, "inverter_home",
                     chint_demo.catalogue, "2026-12-13T06:00:24+00:00",
                     "2026-12-13T06:00:26+00:00", tolerance_s=0.2)
    rows = {row["meter"]: row for row in result["comparisons"]}
    assert all(row["paired"] <= row["meter_observations"]
               for row in rows.values())
    assert result["coverage"]["note"].startswith("Counts across all mapped")


def test_comparison_exposes_phase_polarity_disagreement(chint_demo):
    result = compare(chint_demo.meter_db, chint_demo.inverter_db,
                     chint_demo.lab.meter_id, "inverter_lab",
                     chint_demo.catalogue, "2026-12-13T05:59:00+00:00",
                     "2026-12-13T06:01:00+00:00", tolerance_s=2.0)
    rows = {row["meter"]: row for row in result["comparisons"]}
    # CHINT phase B active power is negative in the fixture while the inverter
    # counterpart is positive. The disagreement is reported, never corrected.
    assert rows["grid_active_power_b"]["sign_disagreements"] > 0
    assert rows["grid_active_power_b"]["paired"] > 0
    assert rows["grid_active_power_b"]["status"] == "compared"


def test_comparison_energy_is_clearly_unqualified(chint_demo):
    result = compare(chint_demo.meter_db, chint_demo.inverter_db,
                     chint_demo.home.meter_id, "inverter_home",
                     chint_demo.catalogue, "2026-12-13T05:59:00+00:00",
                     "2026-12-13T06:01:00+00:00", tolerance_s=2.0)
    energy = result["energy"]
    assert energy["chint_integrated_active_power"]["status"] == "calculated"
    assert energy["inverter_integrated_pcc_active_power"]["status"] == "calculated"
    assert energy["difference"]["qualified"] is False
    assert "not evidence of a physical energy discrepancy" in \
        energy["difference"]["note"]
    positive = energy["counter_deltas"]["chint:active_energy_positive_total"]
    assert positive["status"] == "endpoint_difference_only"
    assert positive["note"].startswith("Not a verified increment")


def test_no_meter_or_inverter_window_reports_unavailable(chint_demo):
    result = compare(chint_demo.meter_db, chint_demo.inverter_db,
                     chint_demo.home.meter_id, "inverter_home",
                     chint_demo.catalogue, "2026-12-14T00:00:00+00:00",
                     "2026-12-14T00:01:00+00:00", tolerance_s=2.0)
    rows = {row["meter"]: row for row in result["comparisons"]}
    assert rows["grid_voltage_ua"]["status"] == "no_meter_observations"
    assert rows["grid_voltage_ua"]["paired"] == 0
    assert result["energy"]["chint_integrated_active_power"]["status"] == \
        "insufficient_observations"
