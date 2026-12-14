"""Battery identity, capacity provenance and metadata-integrity tests."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ari_sofar.auxiliary import AuxiliaryDefinition, decode_auxiliary
from ari_sofar.battery import (configured_capacity_estimate, decode_pack_layout,
                               decode_served_pack, inferred_nominal_capacity,
                               module_profile, online_groups)
from ari_sofar.devices import get_device, load_settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.queries import EvidenceQueries
from ari_sofar.web.routes import _battery_pack, _metadata

ROOT = Path(__file__).parents[1]
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
NOW = datetime.now(timezone.utc)


def observation(value, name, snapshot_id, register, unit, raw, at=None):
    return {
        "value": value, "unit": unit, "source": "device_reported_provisional",
        "validation_status": "documented_unverified",
        "observed_at": (at or (NOW - timedelta(seconds=30))).isoformat(),
        "register": register, "raw_words": list(raw),
        "snapshot_id": snapshot_id, "snapshot_completed_at": None,
        "definition_source": "synthetic", "decoder_version": "test",
        "catalogue_id": "sofar_g3_aux_122_research",
        "catalogue_version": "0.4.0-candidate4"}


def snapshot(snapshot_id, completed, inputs):
    return {"snapshot_id": snapshot_id, "started_at": completed,
            "completed_at": completed,
            "catalogue_id": "sofar_g3_aux_122_research",
            "catalogue_version": "0.4.0-candidate4",
            "inputs": inputs}


def module_inputs(snapshot_id, completed, manufacturer="BTS 5K", layout=0x0201):
    return snapshot(snapshot_id, completed, {
        "bms_manufacturer": observation(manufacturer, "bms_manufacturer",
                                       snapshot_id, 0x9007, "text", (0x4254, 0x5320, 0x354B, 0)),
        "bms_pack_layout": observation(layout, "bms_pack_layout",
                                       snapshot_id, 0x900D, "raw", (0x0201,)),
    })


def configured_inputs(snapshot_id, completed, amp_hours=25.6, voltage=400.0):
    return snapshot(snapshot_id, completed, {
        "battery_configured_capacity_ah": observation(
            amp_hours, "battery_configured_capacity_ah", snapshot_id, 0x104F, "Ah", (256,)),
        "battery_rated_voltage": observation(
            voltage, "battery_rated_voltage", snapshot_id, 0x1050, "V", (4000,)),
    })


def evidence(module=None, configured=None, attempt=None, latest=None):
    return {"attempt": attempt, "latest_completed_snapshot_id": latest,
            "latest_completed_at": None,
            "methods": {"module_profile": module, "configured": configured}}


def discovery():
    return {"values": {}, "last_attempt_at": None, "attempt": None,
            "serial_observed": False, "serial_matches_config": None}


def completed_attempt(snapshot_id, completed):
    return {"snapshot_id": snapshot_id, "started_at": completed,
            "completed_at": completed, "discovery_status": "completed"}


def test_online_groups_is_a_bitmap_not_a_module_count():
    assert online_groups(0x0003) == [1, 2]
    assert online_groups(0x0000) == []
    assert online_groups(0x8001) == [1, 16]
    assert online_groups(None) is None
    assert online_groups(70000) is None


def test_served_pack_decoding_keeps_zero_based_indices():
    assert decode_served_pack(0x0100) == {
        "value": 0x0100, "group_index": 1, "pack_index": 0,
        "group_number": 2, "pack_number": 1}
    assert decode_served_pack(None) is None


def test_pack_evidence_requires_identical_served_pack(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    try:
        at = NOW.isoformat()
        snapshot = "pack-snapshot"
        store.begin_auxiliary(snapshot, DEVICE.id, "bounded_research", at,
                              "sofar_g3_aux_122_research", "0.4.0-candidate4", "test")
        for name, address, value, unit in (
            ("bms_served_pack", 0x9044, 0x0100, "raw"),
            ("bms_pack_remaining_ah", 0x9072, 120.0, "Ah"),
            ("bms_pack_full_ah", 0x9073, 128.0, "Ah"),
            ("bms_pack_cycles", 0x9074, 12, "cycle"),
            ("bms_served_pack", 0x9044, 0x0100, "raw"),
        ):
            block = store.add_auxiliary_block(snapshot, name, BlockResult(
                name, address, 1, NOW, NOW, 1, (1,), "success"))
            store.add_auxiliary_value(block, value, unit, None,
                                      "documented_unverified", "test", "test")
        store.finish_auxiliary(snapshot, at)
        evidence = EvidenceQueries(store.path).battery_pack_evidence(DEVICE.id)
        assert evidence["served_pack"]["identical"] is True
        assert evidence["values"]["bms_pack_full_ah"]["value"] == 128.0
        pack = _battery_pack(DEVICE, evidence)
        assert pack["state"] == "identified"
        assert pack["served_pack"]["group_number"] == 2
        assert pack["values"]["bms_pack_remaining_ah"]["unit"] == "Ah"
    finally:
        store.close()


def test_pack_evidence_marks_a_changed_served_pack_unassigned():
    evidence = {
        "snapshot_id": "pack-snapshot", "kind": "bounded_research",
        "started_at": NOW.isoformat(), "completed_at": NOW.isoformat(),
        "discovery_status": "completed",
        "served_pack": {"raw": 0x0100, "before": 0x0100, "after": 0x0101,
                        "identical": False},
        "values": {"bms_pack_remaining_ah": {
            "value": 120.0, "unit": "Ah", "register": 0x9072,
            "observed_at": NOW.isoformat(), "snapshot_id": "pack-snapshot"}}}
    pack = _battery_pack(DEVICE, evidence)
    assert pack["state"] == "changed"
    assert pack["served_pack"]["before"] == 0x0100
    assert pack["served_pack"]["after"] == 0x0101
    assert pack["values"]["bms_pack_remaining_ah"]["value"] == 120.0


def test_pack_values_with_remaining_above_full_are_marked_unresolved():
    evidence = {
        "snapshot_id": "pack-snapshot", "kind": "bounded_research",
        "started_at": NOW.isoformat(), "completed_at": NOW.isoformat(),
        "discovery_status": "completed",
        "served_pack": {"raw": 0, "before": 0, "after": 0, "identical": True},
        "values": {
            "bms_pack_remaining_ah": {
                "value": 253.3, "unit": "Ah", "register": 0x9072,
                "observed_at": NOW.isoformat(), "snapshot_id": "pack-snapshot"},
            "bms_pack_full_ah": {
                "value": 107.9, "unit": "Ah", "register": 0x9073,
                "observed_at": NOW.isoformat(), "snapshot_id": "pack-snapshot"}}}
    pack = _battery_pack(DEVICE, evidence)
    assert pack["state"] == "values_unresolved"
    assert pack["consistency"] == "remaining_exceeds_full"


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


def test_configured_capacity_uses_rated_voltage_not_instantaneous_voltage():
    estimate = configured_capacity_estimate(25.6, 400.0)
    assert estimate["nominal_kwh"] == 10.24
    assert estimate["method"] == "configured_capacity_times_rated_voltage"
    assert estimate["validation_status"] == "documented_candidate"
    assert "configuration" in estimate["basis"]
    assert configured_capacity_estimate(0, 400) is None
    assert configured_capacity_estimate(25.6, 0) is None
    assert configured_capacity_estimate(None, 400) is None


def test_capacity_requires_one_snapshot_and_exposes_provenance():
    completed = NOW.isoformat()
    configured = configured_inputs("snap-b", completed)
    module = module_inputs("snap-a", completed)
    payload = _metadata(DEVICE, discovery(), evidence(
        module=module, configured=configured,
        attempt=completed_attempt("snap-b", completed), latest="snap-b"))
    capacity = payload["battery_capacity_inferred"]
    # Only the module profile is used; the 200 Ah/450 V configuration profile
    # contradicts it and stays explicitly unresolved.
    assert capacity["method"] == "calculated_from_module_profile"
    assert capacity["nominal_kwh"] == 10.24
    assert capacity["snapshot_id"] == "snap-a"
    assert capacity["compatibility"] == "same_snapshot"
    assert capacity["freshness"]["state"] == "last_known"
    assert capacity["inputs"]["bms_manufacturer"]["raw_words"] == [
        0x4254, 0x5320, 0x354B, 0]
    assert capacity["configuration_candidate"]["state"] == "unresolved_not_used"


def test_configured_capacity_alone_is_not_presented_as_nominal_capacity():
    completed = NOW.isoformat()
    configured = configured_inputs("snap-b", completed)
    payload = _metadata(DEVICE, discovery(), evidence(
        configured=configured, attempt=completed_attempt("snap-b", completed),
        latest="snap-b"))
    assert payload["battery_capacity_inferred"] is None


def test_capacity_inputs_from_different_snapshots_are_never_combined():
    completed = NOW.isoformat()
    # Module identity in snapshot A, layout missing; no method has both inputs.
    module = snapshot("snap-a", completed, {
        "bms_manufacturer": observation("BTS 5K", "bms_manufacturer", "snap-a",
                                       0x9007, "text", (0x4254,))})
    payload = _metadata(DEVICE, discovery(), evidence(
        module=module, attempt=completed_attempt("snap-a", completed), latest="snap-a"))
    assert payload["battery_capacity_inferred"] is None


def test_stale_capacity_remains_visible_with_age_and_status():
    old = (NOW - timedelta(hours=5)).isoformat()
    module = module_inputs("snap-old", old)
    payload = _metadata(DEVICE, discovery(), evidence(
        module=module, attempt=completed_attempt("snap-old", old), latest="snap-old"))
    capacity = payload["battery_capacity_inferred"]
    assert capacity["freshness"]["state"] == "stale"
    assert capacity["freshness"]["age_seconds"] >= 4 * 3600
    assert capacity["freshness"]["refresh"] == "completed"
    assert capacity["nominal_kwh"] == 10.24


def test_newer_refresh_without_capacity_inputs_keeps_last_known():
    completed = NOW.isoformat()
    older = (NOW - timedelta(minutes=20)).isoformat()
    module = module_inputs("snap-old", older)
    payload = _metadata(DEVICE, discovery(), evidence(
        module=module, attempt=completed_attempt("snap-new", completed),
        latest="snap-new"))
    capacity = payload["battery_capacity_inferred"]
    assert capacity["snapshot_id"] == "snap-old"
    assert capacity["freshness"]["state"] == "last_known"
    assert capacity["freshness"]["refresh"] == "completed_without_capacity_inputs"


def test_interrupted_refresh_marks_capacity_as_last_known():
    completed = NOW.isoformat()
    module = module_inputs("snap-a", completed)
    attempt = {"snapshot_id": "snap-b", "started_at": completed,
               "completed_at": None, "discovery_status": "interrupted"}
    payload = _metadata(DEVICE, discovery(), evidence(
        module=module, attempt=attempt, latest="snap-a"))
    capacity = payload["battery_capacity_inferred"]
    assert capacity["freshness"]["refresh"] == "interrupted"
    assert payload["discovery"]["refresh_state"] == "interrupted"


def test_metadata_separates_inferred_capacity_from_configured_reference():
    completed = NOW.isoformat()
    module = module_inputs("snap-a", completed)
    with_reference = replace(DEVICE, battery_capacity_kwh=10.24)
    payload = _metadata(with_reference, discovery(), evidence(
        module=module, attempt=completed_attempt("snap-a", completed),
        latest="snap-a"))
    assert payload["battery_capacity_kwh"] == 10.24
    assert payload["battery_capacity_source"] == "configured_reference"
    assert payload["battery_capacity_inferred"]["nominal_kwh"] == 10.24
    assert payload["battery_capacity_inferred"]["method"] == "calculated_from_module_profile"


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


def test_pcc_source_evidence_reads_structured_targeted_research_payload(tmp_path):
    store = Store(tmp_path / "pcc-structured.sqlite")
    try:
        at = NOW.isoformat()
        snapshot = "targeted-structured"
        store.begin_auxiliary(snapshot, DEVICE.id, "targeted_regulation_research",
                              at, "sofar_g3_aux_122_research",
                              "0.6.0-candidate7", "ari-sofar-targeted-research/0.1.0")
        for name, address, candidate, interpretation, raw in (
            ("pcc_measurement_source_mode", 0x1060, 1, "meter", (1,)),
            ("ct_ratio", 0x1062, 40, None, (40,)),
        ):
            block = store.add_auxiliary_block(snapshot, name, BlockResult(
                name, address, 1, NOW, NOW, 1, raw, "success"))
            payload = {
                "block": name,
                "fields": {name: {
                    "parameter_id": name, "raw_words": list(raw),
                    "decoded_candidate": candidate,
                    "interpretation": interpretation,
                    "capability_status": "declared_unsupported",
                    "semantic_status": "documented_unverified",
                }},
                "capability_mask": {"status": "declared_unsupported"},
            }
            store.add_auxiliary_value(block, payload, "mixed", None,
                                      "documented_unverified", "test", "test")
        store.finish_auxiliary(snapshot, at, status="completed")
        evidence = EvidenceQueries(store.path).pcc_source_evidence(DEVICE.id)
        payload = _metadata(DEVICE, discovery(), None, None, evidence)
        source = payload["pcc_source"]
        assert source["mode"] == 1 and source["label"] == "power meter"
        assert source["ct_ratio"] == 40
        assert source["snapshot_id"] == snapshot
        assert source["raw_words"] == [1]
    finally:
        store.close()


def test_pcc_source_evidence_exposes_sample_mode_and_ct_ratio(tmp_path):
    store = Store(tmp_path / "pcc.sqlite")
    try:
        at = NOW.isoformat()
        snapshot = "pcc-source"
        store.begin_auxiliary(snapshot, DEVICE.id, "bounded_research", at,
                              "sofar_g3_aux_122_research", "0.4.1-candidate5", "test")
        for name, address, value, unit, interpretation in (
            ("config_battery_mask", 0x1040, "0x0000000407FFFFFF", "bitmask", None),
            ("pcc_measurement_source_mode", 0x1060, 1, "mode", "meter"),
            ("ct_ratio", 0x1062, 40, "ratio", None),
        ):
            block = store.add_auxiliary_block(snapshot, name, BlockResult(
                name, address, 1, NOW, NOW, 1, (1,), "success"))
            store.add_auxiliary_value(block, value, unit, interpretation,
                                      "documented_unverified", "test", "test")
        store.finish_auxiliary(snapshot, at)
        evidence = EvidenceQueries(store.path).pcc_source_evidence(DEVICE.id)
        payload = _metadata(DEVICE, discovery(), None, None, evidence)
        source = payload["pcc_source"]
        assert source["mode"] == 1 and source["label"] == "power meter"
        assert source["register"] == 0x1060
        assert source["ct_ratio"] == 40 and source["ct_ratio_register"] == 0x1062
        assert source["snapshot_id"] == snapshot
        assert "physical meter presence" in source["note"]
        assert _metadata(DEVICE, discovery(), None, None, None)["pcc_source"] is None
    finally:
        store.close()
