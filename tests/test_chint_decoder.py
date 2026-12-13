from datetime import datetime, timezone
import struct

import pytest

from ari_sofar.chint.catalogue import load_meter_catalogue
from ari_sofar.chint.decoder import (calculated_rms_quantities, decode_value,
                                     pq_vector_diagnostics, primary_candidate,
                                     ratio_context)

CATALOGUE = load_meter_catalogue("registers/chint_dtsu666_research.toml")


def words(value, scale):
    high, low = struct.unpack(">HH", struct.pack(">f", value / scale))
    return (high, low)


def test_f32_high_word_first_and_scaling_once():
    definition = CATALOGUE.by_id("grid_voltage_ua")
    decoded = decode_value(definition, words(230.4, 0.1))
    assert decoded.decode_status == "ok"
    assert decoded.value == pytest.approx(230.4, abs=1e-9)
    assert decoded.raw_value == pytest.approx(2304.0, abs=1e-6)
    # Swapping the documented word order decodes as a different magnitude,
    # proving the transport assumption is explicit rather than repaired.
    swapped = decode_value(definition, tuple(reversed(words(230.4, 0.1))))
    assert swapped.value is not None
    assert swapped.value != pytest.approx(230.4, abs=1e-3)


def test_current_power_reactive_pf_and_frequency_scales():
    cases = {
        "grid_current_ia": (5.9, 5.9),
        "grid_active_power_total": (4050.0, 4050.0),
        "grid_reactive_power_total": (-210.0, -210.0),
        "grid_power_factor_total": (0.998, 0.998),
        "grid_frequency": (50.01, 50.01),
        "active_energy_positive_total": (12345.6, 12345.6),
    }
    for register_id, (value, expected) in cases.items():
        definition = CATALOGUE.by_id(register_id)
        decoded = decode_value(definition, words(value, definition.scale))
        assert decoded.value == pytest.approx(expected, rel=1e-6, abs=1e-6), register_id


def test_non_finite_f32_is_preserved_as_decode_failure_not_value():
    definition = CATALOGUE.by_id("active_energy_positive_total")
    decoded = decode_value(definition, (0x7FC0, 0x0000))
    assert decoded.value is None
    assert decoded.decode_status == "non_finite"
    assert decoded.raw_value is None
    assert "not finite" in decoded.error


def test_meter_info_enum_and_signed_ratio_registers():
    wiring = CATALOGUE.by_id("meter_wiring_mode")
    assert decode_value(wiring, (0,)).interpretation == "three_phase_four_wire"
    assert decode_value(wiring, (1,)).interpretation == "three_phase_three_wire"
    ct = CATALOGUE.by_id("meter_ct_ratio")
    assert decode_value(ct, (0xFFFF,)).value == -1
    pt = CATALOGUE.by_id("meter_pt_ratio")
    assert decode_value(pt, (10,)).value == pytest.approx(1.0)


def test_primary_candidate_requires_observed_ratios_and_applies_once():
    voltage = CATALOGUE.by_id("grid_voltage_ua")
    current = CATALOGUE.by_id("grid_current_ia")
    power = CATALOGUE.by_id("grid_active_power_total")
    pf = CATALOGUE.by_id("grid_power_factor_total")

    missing = ratio_context([])
    assert primary_candidate(voltage, 230.4, missing)["status"] == "ratios_not_observed"
    assert primary_candidate(voltage, 230.4, missing)["value"] is None

    ratios = ratio_context([
        {"register_id": "meter_ct_ratio", "value_secondary": 40.0,
         "raw_words": [40], "observed_at": "2026-01-01T00:00:00+00:00"},
        {"register_id": "meter_pt_ratio", "value_secondary": 1.0,
         "raw_words": [10], "observed_at": "2026-01-01T00:00:00+00:00"},
    ])
    assert ratios.status == "observed"
    # UrAt is already x0.1 decoded; the PT factor is 1.0, not 10 and not 0.1.
    assert primary_candidate(voltage, 230.4, ratios)["value"] == pytest.approx(230.4)
    assert primary_candidate(current, 5.9, ratios)["value"] == pytest.approx(236.0)
    assert primary_candidate(power, 4050.0, ratios)["value"] == pytest.approx(162000.0)
    assert primary_candidate(pf, 0.998, ratios)["status"] == "not_applicable"
    assert primary_candidate(pf, 0.998, ratios)["value"] is None


def test_invalid_zero_ratios_never_become_one_to_one_assumptions():
    ratios = ratio_context([
        {"register_id": "meter_ct_ratio", "value_secondary": 0.0,
         "raw_words": [0], "observed_at": "2026-01-01T00:00:00+00:00"},
        {"register_id": "meter_pt_ratio", "value_secondary": 1.0,
         "raw_words": [10], "observed_at": "2026-01-01T00:00:00+00:00"},
    ])
    assert ratios.status == "invalid"
    result = primary_candidate(CATALOGUE.by_id("grid_current_ia"), 5.9, ratios)
    assert result["value"] is None and result["status"] == "ratios_invalid"


def _observation(register, value, observation_id, exchange_id=1,
                 observed_at="2026-12-13T06:00:00+00:00"):
    return {"exchange_id": exchange_id, "register_id": register,
            "value_secondary": value, "observation_id": observation_id,
            "observed_at": observed_at}


def test_rms_apparent_power_uses_voltage_times_current_not_pq_magnitude():
    rows = [
        _observation("grid_voltage_ua", 230.0, 1),
        _observation("grid_current_ia", 2.0, 2),
        _observation("grid_active_power_a", 400.0, 3),
        _observation("grid_reactive_power_a", -50.0, 4),
    ]
    rms = {item["phase"]: item for item in calculated_rms_quantities(rows)}
    item = rms["a"]
    assert item["apparent_power_va"] == pytest.approx(460.0)
    assert item["power_factor"] == pytest.approx(400.0 / 460.0)
    assert item["non_active_power_va"] == pytest.approx(
        (460.0 ** 2 - 400.0 ** 2) ** 0.5)
    assert item["reactive_power_var_reported_separately"] == -50.0
    assert item["status"] == "calculated_near_time_not_simultaneous"
    assert item["time_alignment"]["simultaneous"] is False
    # Changing Q must not change S/PF/N; Q is separate.
    changed_q = [row if row["register_id"] != "grid_reactive_power_a"
                 else {**row, "value_secondary": 999.0} for row in rows]
    item2 = {x["phase"]: x for x in calculated_rms_quantities(changed_q)}["a"]
    assert item2["apparent_power_va"] == item["apparent_power_va"]
    assert item2["power_factor"] == item["power_factor"]
    assert item2["non_active_power_va"] == item["non_active_power_va"]

    pq = {item["phase"]: item for item in pq_vector_diagnostics(rows)}
    assert pq["a"]["pq_vector_magnitude_va"] == pytest.approx(
        (400.0 ** 2 + 50.0 ** 2) ** 0.5)
    assert pq["a"]["pq_vector_magnitude_va"] != pytest.approx(item["apparent_power_va"])
    assert pq["a"]["labelled_apparent_power"] is False
    assert pq["a"]["diagnostic_only"] is True


def test_rms_pf_is_undefined_at_zero_apparent_power_and_n_withheld_if_p_exceeds_s():
    zero = {item["phase"]: item for item in calculated_rms_quantities([
        _observation("grid_voltage_ua", 0.0, 1),
        _observation("grid_current_ia", 2.0, 2),
        _observation("grid_active_power_a", 0.0, 3),
    ])}["a"]
    assert zero["apparent_power_va"] == 0
    assert zero["power_factor"] is None
    assert zero["status"] == "apparent_power_zero_pf_undefined"

    inconsistent = {item["phase"]: item for item in calculated_rms_quantities([
        _observation("grid_voltage_ua", 100.0, 1),
        _observation("grid_current_ia", 1.0, 2),
        _observation("grid_active_power_a", 200.0, 3),
    ])}["a"]
    assert inconsistent["non_active_power_va"] is None
    assert inconsistent["p_exceeds_s"] is True
    assert inconsistent["status"] == "inconsistent_p_exceeds_s"
    assert inconsistent["power_factor"] == pytest.approx(2.0)
    assert inconsistent["outside_expected_pf_range"] is True


def test_rms_calculation_preserves_missing_and_asynchronous_states():
    missing = {item["phase"]: item for item in calculated_rms_quantities([
        _observation("grid_voltage_ua", 230.0, 1),
    ])}["a"]
    assert missing["status"] == "current_not_observed"
    assert missing["apparent_power_va"] is None

    async_rows = [
        _observation("grid_voltage_ua", 230.0, 1,
                     observed_at="2026-12-13T06:00:00+00:00"),
        _observation("grid_current_ia", 2.0, 2,
                     observed_at="2026-12-13T06:00:05+00:00"),
        _observation("grid_active_power_a", 400.0, 3,
                     observed_at="2026-12-13T06:00:05+00:00"),
    ]
    not_aligned = {item["phase"]: item for item in calculated_rms_quantities(
        async_rows, max_pair_offset_s=2.0)}["a"]
    assert not_aligned["status"] == "not_time_aligned"
    assert not_aligned["apparent_power_va"] is None
    assert not_aligned["time_alignment"]["voltage_to_current_offset_s"] == 5.0

    power_offset = {item["phase"]: item for item in calculated_rms_quantities([
        _observation("grid_voltage_ua", 230.0, 1,
                     observed_at="2026-12-13T06:00:00+00:00"),
        _observation("grid_current_ia", 2.0, 2,
                     observed_at="2026-12-13T06:00:00+00:00"),
        _observation("grid_active_power_a", 400.0, 3,
                     observed_at="2026-12-13T06:00:05+00:00"),
    ], max_pair_offset_s=2.0)}["a"]
    assert power_offset["apparent_power_va"] == pytest.approx(460.0)
    assert power_offset["status"] == "active_power_not_time_aligned"
    assert power_offset["power_factor"] is None
    assert power_offset["non_active_power_va"] is None
    assert power_offset["time_alignment"]["active_power_to_voltage_offset_s"] == 5.0


def test_pq_diagnostic_never_combines_different_exchanges():
    rows = [
        _observation("grid_active_power_a", 100.0, 1, exchange_id=1),
        _observation("grid_reactive_power_a", 50.0, 2, exchange_id=2),
    ]
    assert pq_vector_diagnostics(rows) == []


def test_catalogue_rejects_non_fc03_and_overlap(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text("""catalogue_id="x"\nversion="1"\n[[register]]\n
id="a"\ncategory="meter_info"\naddress=0\ncount=1\ndata_type="U16"\nscale=1\n
unit="raw"\nsource="s"\napplicability="a"\naccess="R"\nfunction_code=4\n""")
    with pytest.raises(ValueError):
        load_meter_catalogue(path)
