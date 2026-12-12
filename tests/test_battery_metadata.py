"""Battery identity, capacity provenance and configuration-reference tests."""
from dataclasses import replace
from pathlib import Path

from ari_sofar.auxiliary import AuxiliaryDefinition, decode_auxiliary
from ari_sofar.battery import (decode_pack_layout, inferred_nominal_capacity,
                               module_profile)
from ari_sofar.devices import get_device, load_settings
from ari_sofar.web.routes import _metadata

ROOT = Path(__file__).parents[1]
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")


def discovery(manufacturer="BTS 5K", layout=0x0201):
    def value(name, item, unit="raw", register=0x9007):
        return {"value": item, "unit": unit, "source": "device_reported_provisional",
                "validation_status": "documented_unverified",
                "observed_at": "2026-12-12T12:52:00+00:00",
                "register": register, "definition_source": "synthetic",
                "decoder_version": "test", "catalogue_id": "test",
                "catalogue_version": "test"}
    return {"values": {"bms_manufacturer": value("manufacturer", manufacturer, "text"),
                       "bms_pack_layout": value("layout", layout)},
            "last_attempt_at": "2026-12-12T12:52:00+00:00",
            "serial_observed": False, "serial_matches_config": None}


def test_pack_layout_uses_documented_byte_order_without_inventing_counts():
    layout = decode_pack_layout(0x0201)
    assert (layout.parallel_groups, layout.packs_per_group, layout.modules) == (2, 1, 2)
    assert decode_pack_layout(0x0104).modules == 4
    assert decode_pack_layout(0x0001) is None  # no parallel group: unusable
    assert decode_pack_layout(0x0100) is None  # no pack per group: unusable
    assert decode_pack_layout(None) is None
    assert decode_pack_layout(70000) is None


def test_module_profile_is_exact_and_case_insensitive():
    assert module_profile("BTS 5K")["nominal_kwh"] == 5.12
    assert module_profile("  bts   5k ")["module"] == "BTS 5K"
    assert module_profile("BTS 10K") is None
    assert module_profile(None) is None
    assert module_profile("") is None


def test_nominal_capacity_is_labelled_as_calculated_documented_candidate():
    capacity = inferred_nominal_capacity("BTS 5K", 0x0201)
    assert capacity["nominal_kwh"] == 10.24
    assert capacity["modules"] == 2
    assert capacity["method"] == "calculated_from_module_profile"
    assert capacity["validation_status"] == "documented_candidate"
    assert "datasheet" in capacity["sources"][0].lower()
    assert "not usable energy" in capacity["limitations"]
    assert inferred_nominal_capacity("Unknown", 0x0201) is None
    assert inferred_nominal_capacity("BTS 5K", 0x0100) is None


def test_metadata_separates_inferred_capacity_from_configured_reference():
    inferred = _metadata(DEVICE, discovery())
    assert inferred["battery_capacity_inferred"]["nominal_kwh"] == 10.24
    assert inferred["battery_capacity_kwh"] is None

    configured = replace(DEVICE, battery_capacity_kwh=10.24)
    both = _metadata(configured, discovery())
    assert both["battery_capacity_kwh"] == 10.24
    assert both["battery_capacity_source"] == "configured_reference"
    assert both["battery_capacity_inferred"]["nominal_kwh"] == 10.24

    unknown = _metadata(DEVICE, discovery(manufacturer="Unknown"))
    assert unknown["battery_capacity_inferred"] is None
    assert unknown["battery_capacity_kwh"] is None


def test_ascii_definition_accepts_trailing_nul_padding_only():
    definition = AuxiliaryDefinition(
        id="manufacturer", category="bms_identity", address=0x9007, count=4,
        data_type="ASCII", scale=1, unit="text", access="R",
        source="test", applicability="test", enum={}, sentinels={})
    decoded = decode_auxiliary(definition, (0x4254, 0x5320, 0x354B, 0x0000))
    assert decoded["value"] == "BTS 5K"
    # Embedded NUL or control bytes still fail instead of becoming a string.
    for words in ((0x4254, 0x0020, 0x354B, 0x0000), (0x4254, 0x530A, 0x354B, 0x0000)):
        try:
            decode_auxiliary(definition, words)
        except ValueError:
            pass
        else:
            raise AssertionError("non-printable ASCII must stay unresolved")
