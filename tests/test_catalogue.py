from pathlib import Path
import tomllib
import pytest
from ari_sofar.catalogue import load_catalogue
from ari_sofar.decoder import decode_block

ROOT = Path(__file__).parents[1]


def test_catalogue_loads_and_has_expected_sections():
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    assert catalogue.id == "sofar_hyd_g3"
    assert catalogue.at(0x0487).semantic_status == "candidate"
    assert catalogue.at(0x0684).count == 2
    assert catalogue.at(0x0586).description.find("not automatically solar") >= 0


def test_unknown_address_is_not_decoded():
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    assert decode_block(catalogue, 0x0700, [123]) == ()


def test_fixture_is_actual_complete_block_evidence():
    fixture = ROOT / "tests/fixtures/sofar_lab_test.jsonl"
    record = tomllib.loads("") if False else __import__("json").loads(fixture.read_text().splitlines()[0])
    assert record["device_id"] == "inverter_lab"
    assert [(b["address"], len(b["raw"])) for b in record["blocks"].values()] == [
        (0x0484, 42), (0x0584, 6), (0x0604, 6)]
