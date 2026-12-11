from pathlib import Path
import tomllib
import pytest
from ari_sofar.catalogue import load_catalogue
from ari_sofar.decoder import decode_block

ROOT = Path(__file__).parents[1]


def test_catalogue_loads_and_has_expected_sections():
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    assert catalogue.id == "sofar_hyd_g3"
    assert catalogue.at(0x0487).id == "inverter_apparent_power_total_reported"
    assert catalogue.at(0x04BD).id == "power_factor_total_reported"
    assert catalogue.at(0x0684).count == 2
    assert catalogue.at(0x0586).description.find("not automatically solar") >= 0
    assert catalogue.compatibility("unverified model", "unverified firmware") == (
        True, "compatible_unverified_wildcard")


def test_unknown_address_is_not_decoded():
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    assert decode_block(catalogue, 0x0700, [123]) == ()


def test_fixture_is_actual_complete_block_evidence():
    fixture = ROOT / "tests/fixtures/sofar_lab_test.jsonl"
    record = tomllib.loads("") if False else __import__("json").loads(fixture.read_text().splitlines()[0])
    assert record["device_id"] == "inverter_lab"
    assert [(b["address"], len(b["raw"])) for b in record["blocks"].values()] == [
        (0x0484, 42), (0x0584, 6), (0x0604, 6)]
    assert record["logger_serial"] == 0


@pytest.mark.parametrize(("old", "new", "message"), [
    ('scale=10', 'scale=-10', "scale"),
    ('scale=10', 'scale=nan', "scale"),
    ('word_order="high_first"', 'word_order="reverse"', "word order"),
    ('byte_order="big"', 'byte_order="little"', "byte order"),
    ('function_code=3', 'function_code=4', "function code"),
    ('data_type="U16"', 'data_type="FLOAT"', "data type"),
    ('address=0x0484', 'address=0x10000', "address"),
    ('sign_status="unvalidated_preserved"', 'sign_status="inverted"', "sign inversion"),
])
def test_invalid_catalogue_configuration_is_rejected(tmp_path, old, new, message):
    source = (ROOT / "registers/sofar_hyd_g3.toml").read_text()
    candidate = tmp_path / "invalid.toml"
    candidate.write_text(source.replace(old, new, 1))
    with pytest.raises(ValueError, match=message):
        load_catalogue(candidate)


def test_overlap_and_incompatible_register_count_rejected(tmp_path):
    source = (ROOT / "registers/sofar_hyd_g3.toml").read_text()
    candidate = tmp_path / "overlap.toml"
    candidate.write_text(source.replace('id="ac_frequency"', 'id="ac_frequency"', 1)
                         .replace('id="energy_counter_candidate_0684"', 'id="energy_counter_candidate_0684"', 1)
                         .replace('address=0x0684', 'address=0x0484', 1))
    with pytest.raises(ValueError, match="overlapping"):
        load_catalogue(candidate)
    candidate.write_text(source.replace('id="ac_frequency"', 'id="ac_frequency"', 1)
                         .replace('count=2\ndata_type="U32"', 'count=1\ndata_type="U32"', 1))
    with pytest.raises(ValueError, match="requires"):
        load_catalogue(candidate)
    candidate.write_text(source.replace('id="inverter_active_power_total"',
                                        'id="ac_frequency"', 1))
    with pytest.raises(ValueError, match="identifiers"):
        load_catalogue(candidate)
