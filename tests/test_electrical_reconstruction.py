"""v0.8.3/v0.8.3.1 experimental electrical reconstruction and provenance.

All fixtures are synthetic and isolated. These tests pin the mandated numerical
cases, withholding rules, bounded operating-state freshness/topology
applicability, historical causality, export full precision and backward
compatibility.
"""
import asyncio
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries, derived

ROOT = Path(__file__).parents[1]
BASE = {
    "block_id": 7,
    "cycle_id": "cycle-1",
    "device_id": "synthetic",
    "response_received_at": "2026-01-01T00:00:00+00:00",
    "capability_status": "supported",
    "semantic_status": "provisional",
    "validation_status": "provisional",
}


def _rows(*, u=230.0, i=2.0, p=300.0, pcc_i=2.0, pcc_p=300.0,
          state=2, direct=None, direct_supported=True, phase="l1",
          voltage_block=7, current_block=7, power_block=7,
          state_cycle="cycle-1", state_device="synthetic",
          timestamp=None, state_timestamp=None):
    rows = []
    timestamp = timestamp or BASE["response_received_at"]
    state_timestamp = state_timestamp or timestamp

    def add(name, value, address, *, block_id=7, unit="", cycle=None,
            device=None, timestamp=None, **extra):
        rows.append({
            **BASE,
            "name": name,
            "value": value,
            "measurement_id": len(rows) + 1,
            "raw_address": address,
            "unit": unit,
            "block_id": block_id,
            "cycle_id": cycle or BASE["cycle_id"],
            "device_id": device or BASE["device_id"],
            "response_received_at": timestamp or BASE["response_received_at"],
            **extra,
        })

    add(f"ac_voltage_{phase}", u, 0x048D, block_id=voltage_block, unit="V",
        timestamp=timestamp)
    add(f"inverter_current_{phase}", i, 0x048E, block_id=current_block,
        unit="A", timestamp=timestamp)
    add(f"inverter_active_power_{phase}", p, 0x048F, block_id=power_block,
        unit="W", timestamp=timestamp)
    add(f"pcc_current_{phase}", pcc_i, 0x0492, block_id=current_block,
        unit="A", timestamp=timestamp)
    add(f"pcc_active_power_{phase}", pcc_p, 0x0493, block_id=power_block,
        unit="W", timestamp=timestamp)
    if state is not None:
        add("inverter_operating_state", state, 0x0404, block_id=8,
            unit="code", cycle=state_cycle, device=state_device,
            timestamp=state_timestamp)
    if direct is not None:
        add(f"pcc_voltage_{phase}", direct, 0x04B0, block_id=voltage_block,
            unit="V", timestamp=timestamp,
            capability_status="supported" if direct_supported else "unsupported")
    return rows


@pytest.mark.parametrize("p,pf,nonactive,qmag", [
    (460.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 460.0, 460.0),
    (300.0, 300.0 / 460.0, (460.0 ** 2 - 300.0 ** 2) ** 0.5,
     (460.0 ** 2 - 300.0 ** 2) ** 0.5),
    (-300.0, -300.0 / 460.0, (460.0 ** 2 - 300.0 ** 2) ** 0.5,
     (460.0 ** 2 - 300.0 ** 2) ** 0.5),
])
def test_mandatory_reconstruction_values(p, pf, nonactive, qmag):
    result = derived(_rows(u=230.0, i=2.0, p=p, pcc_p=p))
    apparent = result["inverter_apparent_power_l1"]
    calculated_pf = result["inverter_calculated_pf_l1"]
    n = result["inverter_non_active_power_l1"]
    q = result["inverter_estimated_reactive_power_l1"]
    assert apparent["value"] == pytest.approx(460.0)
    assert apparent["unit"] == "VA"
    assert calculated_pf["value"] == pytest.approx(pf)
    assert calculated_pf["unit"] == "1"
    assert n["value"] == pytest.approx(nonactive)
    assert n["unit"] == "VA"
    assert q["value"] == pytest.approx(qmag)
    assert q["unit"] == "var"
    assert q["formula"] == "|Q|_est ≈ √(S² − P²)"
    assert "Sinusoidal approximation" in q["assumption"]
    assert "direction is unresolved" in q["assumption"]
    assert q["sign"] == "unresolved"
    assert q["signed_q_available"] is False
    assert q["calculated"] is True and q["estimated"] is True
    assert q["origin"] == "calculated_estimate"
    assert q["quantity"] == "estimated_reactive_power_magnitude"
    assert q["location"] == "inverter AC L1"
    assert q["estimate_status"] == "experimental_sinusoidal_magnitude"
    assert q["calculation_version"]
    # The unsigned magnitude is never emitted as a signed Q channel.
    assert not any(key.endswith("signed_reactive_power_l1") for key in result)
    # PCC values use the same topology-valid, same-block evidence.
    assert result["pcc_voltage_estimated_l1"]["value"] == pytest.approx(230.0)
    assert result["pcc_voltage_estimated_l1"]["unit"] == "V"
    assert result["pcc_voltage_estimated_l1"]["formula"] == "U_PCC_est ≈ U_INV"
    assert result["pcc_voltage_estimated_l1"]["calculated"] is False
    assert result["pcc_voltage_estimated_l1"]["estimated"] is True
    assert result["pcc_voltage_estimated_l1"]["origin"] == "estimated"
    assert result["pcc_apparent_power_l1"]["value"] == pytest.approx(460.0)
    assert result["pcc_calculated_pf_l1"]["value"] == pytest.approx(pf)
    assert result["pcc_non_active_power_l1"]["value"] == pytest.approx(nonactive)
    assert result["pcc_estimated_reactive_power_l1"]["value"] == pytest.approx(qmag)
    for key in ("pcc_apparent_power_l1", "pcc_calculated_pf_l1",
                "pcc_non_active_power_l1", "pcc_estimated_reactive_power_l1"):
        assert result[key]["estimated"] is True
        assert result[key]["calculated"] is True
        assert result[key]["unit"] in ("VA", "1", "var")
    assert "pcc_estimated_reactive_power_total" not in result
    assert "inverter_estimated_reactive_power_total" not in result


def test_invalid_triangle_and_invalid_rms_are_withheld_not_clamped():
    invalid = derived(_rows(u=230.0, i=1.0, p=300.0, pcc_i=1.0))
    assert invalid["inverter_apparent_power_l1"]["value"] == pytest.approx(230.0)
    pf = invalid["inverter_calculated_pf_l1"]
    assert pf["value"] == pytest.approx(300.0 / 230.0)
    assert pf["outside_expected_range"] is True
    assert invalid["inverter_non_active_power_l1"]["value"] is None
    assert invalid["inverter_non_active_power_l1"]["p_exceeds_s"] is True
    assert invalid["inverter_estimated_reactive_power_l1"]["value"] is None
    assert invalid["inverter_estimated_reactive_power_l1"]["p_exceeds_s"] is True
    assert invalid["inverter_estimated_reactive_power_l1"]["withheld_reason"] == \
        "p_exceeds_u_times_i"
    assert invalid["pcc_non_active_power_l1"]["value"] is None
    assert invalid["pcc_estimated_reactive_power_l1"]["value"] is None

    # Zero RMS preserves existing zero S/N arithmetic, withholds PF and new estimates.
    zero = derived(_rows(u=0.0, i=0.0, p=0.0, pcc_i=0.0, pcc_p=0.0))
    assert zero["inverter_apparent_power_l1"]["value"] == 0.0
    assert zero["inverter_non_active_power_l1"]["value"] == 0.0
    assert "inverter_calculated_pf_l1" not in zero
    assert zero["inverter_estimated_reactive_power_l1"]["value"] is None
    assert zero["inverter_estimated_reactive_power_l1"]["withheld_reason"] == \
        "zero_or_invalid_rms_for_estimate"
    assert zero["pcc_apparent_power_l1"]["value"] is None
    assert zero["pcc_estimated_reactive_power_l1"]["value"] is None
    assert zero["pcc_apparent_power_l1"]["withheld"] is True
    assert zero["pcc_apparent_power_l1"]["withheld_reason"] == \
        "invalid_or_nonpositive_rms_input"
    assert zero["pcc_apparent_power_l1"]["withheld_category"] == "invalid_source"

    # Missing, non-finite and negative RMS inputs never crash or fabricate.
    for bad_u, bad_i in ((None, 2.0), (float("nan"), 2.0),
                         (230.0, float("inf")), (-1.0, 2.0), (230.0, -2.0)):
        result = derived(_rows(u=bad_u, i=bad_i, p=300.0,
                               pcc_i=bad_i, pcc_p=300.0))
        for key in ("inverter_apparent_power_l1", "inverter_calculated_pf_l1",
                    "inverter_non_active_power_l1",
                    "inverter_estimated_reactive_power_l1"):
            assert key not in result, (bad_u, bad_i, key)
        import math as _math
        if bad_u is None:
            expected_reason = "invalid_source_input"
        elif not _math.isfinite(bad_u) or not _math.isfinite(bad_i):
            expected_reason = "invalid_source_input"
        else:
            expected_reason = "invalid_or_nonpositive_rms_input"
        expected_category = "invalid_source"
        for key in ("pcc_apparent_power_l1", "pcc_estimated_reactive_power_l1"):
            assert result[key]["value"] is None, (bad_u, bad_i, key)
            assert result[key]["withheld"] is True
            assert result[key]["withheld_reason"] == expected_reason
            assert result[key]["withheld_category"] == expected_category


def test_diagnostic_input_is_separate_and_inherits_dagger_qualification():
    rows = _rows(u=230.0, i=2.0, p=300.0)
    for row in rows:
        if row["name"] == "inverter_active_power_l1":
            row["capability_status"] = "unsupported"
            row["diagnostic_display"] = True
            row["diagnostic_reason"] = "mask_unsupported_phase_active_power"
    result = derived(rows)
    assert "inverter_estimated_reactive_power_l1" not in result
    diag = result["inverter_diagnostic_estimated_reactive_power_l1"]
    assert diag["value"] == pytest.approx((460.0 ** 2 - 300.0 ** 2) ** 0.5)
    assert diag["unit"] == "var"
    assert diag["diagnostic_only"] is True
    assert diag["not_calculation_eligible"] is True
    assert diag["capability_status"] == "unsupported"
    assert diag["basis"] == "diagnostic_mask_unsupported_phase_active_power"
    assert diag["source_qualified"] is True
    assert diag["sources"][0]["qualified"] is True
    assert diag["sources"][0]["source_qualification"] == "diagnostic"
    # A mask-unsupported reactive register is not promoted into estimation.
    rows = _rows(u=230.0, i=2.0, p=300.0)
    for row in rows:
        if row["name"] == "inverter_active_power_l1":
            row["capability_status"] = "unsupported"
        if row["name"] == "ac_voltage_l1":
            row["capability_status"] = "unsupported"
    result = derived(rows)
    assert "inverter_estimated_reactive_power_l1" not in result
    assert "inverter_diagnostic_estimated_reactive_power_l1" not in result
    assert result["pcc_estimated_reactive_power_l1"]["value"] is None
    assert result["pcc_estimated_reactive_power_l1"]["withheld_reason"] == \
        "unsupported_source_input"
    assert result["pcc_estimated_reactive_power_l1"]["withheld_category"] == \
        "unsupported_source"


def test_recorded_block_device_cycle_timestamp_and_phase_mismatch_withhold():
    # Different block, device, cycle, timestamp or phase is never mixed.
    for kwargs in (
        {"voltage_block": 7, "current_block": 8},
        {"voltage_block": 7, "power_block": 8},
    ):
        result = derived(_rows(**kwargs))
        assert "inverter_estimated_reactive_power_l1" not in result
        assert result["pcc_voltage_estimated_l1"]["value"] is None
        assert result["pcc_voltage_estimated_l1"]["withheld_reason"] == \
            "source_evidence_not_colocated"
        assert result["pcc_voltage_estimated_l1"]["withheld_category"] == \
            "source_mismatch"
    rows = _rows()
    rows[0]["response_received_at"] = "2026-01-01T00:00:01+00:00"
    result = derived(rows)
    assert "inverter_estimated_reactive_power_l1" not in result
    assert result["pcc_voltage_estimated_l1"]["value"] is None
    assert result["pcc_voltage_estimated_l1"]["withheld_reason"] == \
        "source_evidence_not_colocated"
    rows = _rows()
    rows[1]["device_id"] = "other-device"
    result = derived(rows)
    assert "inverter_estimated_reactive_power_l1" not in result
    assert result["pcc_voltage_estimated_l1"]["value"] == pytest.approx(230.0)
    rows = _rows()
    rows[3]["device_id"] = "other-device"
    result = derived(rows)
    assert result["pcc_voltage_estimated_l1"]["value"] is None
    assert result["pcc_voltage_estimated_l1"]["withheld_reason"] == \
        "source_evidence_not_colocated"
    assert result["inverter_estimated_reactive_power_l1"]["value"] == pytest.approx(
        (460.0 ** 2 - 300.0 ** 2) ** 0.5)
    rows = _rows()
    rows[2]["cycle_id"] = "other-cycle"
    result = derived(rows)
    assert "inverter_estimated_reactive_power_l1" not in result
    assert result["pcc_voltage_estimated_l1"]["value"] == pytest.approx(230.0)
    rows = _rows()
    rows[4]["cycle_id"] = "other-cycle"
    result = derived(rows)
    assert result["pcc_voltage_estimated_l1"]["value"] is None
    assert result["pcc_voltage_estimated_l1"]["withheld_reason"] == \
        "source_evidence_not_colocated"
    # L1 voltage/P with only L2 current cannot calculate L1 or L2.
    rows = _rows(phase="l1")
    for row in rows:
        if row["name"] == "inverter_current_l1":
            row["name"] = "inverter_current_l2"
        if row["name"] == "pcc_current_l1":
            row["name"] = "pcc_current_l2"
    result = derived(rows)
    assert "inverter_apparent_power_l1" not in result
    assert "inverter_estimated_reactive_power_l1" not in result
    assert result["pcc_voltage_estimated_l1"]["value"] is None
    assert result["pcc_voltage_estimated_l1"]["withheld_reason"] == \
        "missing_required_input"
    assert result["pcc_voltage_estimated_l1"]["withheld_category"] == \
        "missing_input"
    assert result["pcc_voltage_estimated_l1"]["missing_sources"] == [
        "pcc_current_l1"]


def test_pcc_topology_applicability_and_direct_voltage_precedence():
    # Withheld PCC entries expose the actual reason; no value is fabricated.
    for state, state_cycle, state_device, reason, category, state_ts in (
        (None, "cycle-1", "synthetic", "operating_state_not_present",
         "topology_restriction", None),
        (8, "cycle-1", "synthetic", "not_documented_grid_connected_state",
         "topology_restriction", None),
        (1, "cycle-1", "synthetic", "not_documented_grid_connected_state",
         "topology_restriction", None),
        (2, "cycle-2", "synthetic", "operating_state_after_measurement",
         "topology_restriction", "2026-01-01T00:00:01+00:00"),
        (2, "cycle-1", "other-device", "device_or_cycle_mismatch",
         "topology_restriction", None),
        (2, "cycle-1", "synthetic", "operating_state_stale",
         "stale_state", "2025-12-31T23:58:59+00:00"),
    ):
        result = derived(_rows(state=state, state_cycle=state_cycle,
                               state_device=state_device,
                               state_timestamp=state_ts))
        for key in ("pcc_voltage_estimated_l1", "pcc_apparent_power_l1",
                    "pcc_calculated_pf_l1", "pcc_non_active_power_l1",
                    "pcc_estimated_reactive_power_l1"):
            assert result[key]["value"] is None, (state, key)
            assert result[key]["withheld"] is True, (state, key)
            assert result[key]["withheld_reason"] == reason, (state, key)
            assert result[key]["withheld_category"] == category, (state, key)
            assert result[key]["topology_applicability"]["applicable"] is False
        # Inverter phase estimates still depend only on same-block U/I/P.
        assert result["inverter_estimated_reactive_power_l1"]["value"] == pytest.approx(
            (460.0 ** 2 - 300.0 ** 2) ** 0.5)

    # Direct reported PCC voltage strictly takes precedence if available.
    direct = derived(_rows(u=230.0, i=2.0, p=300.0, direct=240.0))
    assert "pcc_voltage_estimated_l1" not in direct
    assert direct["pcc_apparent_power_l1"]["value"] == pytest.approx(480.0)
    assert direct["pcc_apparent_power_l1"]["estimated"] is False
    assert direct["pcc_apparent_power_l1"]["formula"] == "S_PCC = U_PCC × I_PCC"
    assert direct["pcc_apparent_power_l1"]["voltage_basis"] == \
        "direct_reported_pcc_voltage"
    assert direct["pcc_apparent_power_l1"]["sources"][0]["name"] == "pcc_voltage_l1"
    assert direct["pcc_calculated_pf_l1"]["value"] == pytest.approx(300.0 / 480.0)
    assert direct["pcc_non_active_power_l1"]["value"] == pytest.approx(
        (480.0 ** 2 - 300.0 ** 2) ** 0.5)

    # An unusable direct register does not silently fall back to the proxy.
    blocked = derived(_rows(direct=0.0))
    assert "pcc_voltage_estimated_l1" not in blocked
    assert blocked["pcc_apparent_power_l1"]["value"] is None
    assert blocked["pcc_apparent_power_l1"]["withheld_reason"] == \
        "direct_pcc_voltage_invalid"
    assert blocked["pcc_apparent_power_l1"]["withheld_category"] == "invalid_source"
    blocked = derived(_rows(direct=240.0, direct_supported=False))
    assert "pcc_voltage_estimated_l1" not in blocked
    assert blocked["pcc_apparent_power_l1"]["value"] is None
    assert blocked["pcc_apparent_power_l1"]["withheld_reason"] == \
        "direct_pcc_voltage_unsupported"
    assert blocked["pcc_apparent_power_l1"]["withheld_category"] == \
        "unsupported_source"

    # Phase imbalance stays resolved per phase; no phase mixing.
    rows = _rows(u=230.0, i=2.0, p=300.0, pcc_i=2.0, pcc_p=300.0, phase="l1")
    rows += [
        {**BASE, "name": "ac_voltage_l2", "value": 220.0, "measurement_id": 20,
         "raw_address": 0x0498, "unit": "V"},
        {**BASE, "name": "inverter_current_l2", "value": 4.0,
         "measurement_id": 21, "raw_address": 0x0499, "unit": "A"},
        {**BASE, "name": "inverter_active_power_l2", "value": 400.0,
         "measurement_id": 22, "raw_address": 0x049A, "unit": "W"},
        {**BASE, "name": "pcc_current_l2", "value": 3.0,
         "measurement_id": 23, "raw_address": 0x049D, "unit": "A"},
        {**BASE, "name": "pcc_active_power_l2", "value": -250.0,
         "measurement_id": 24, "raw_address": 0x049E, "unit": "W"},
    ]
    result = derived(rows)
    assert result["pcc_voltage_estimated_l1"]["value"] == pytest.approx(230.0)
    assert result["pcc_voltage_estimated_l2"]["value"] == pytest.approx(220.0)
    assert result["pcc_apparent_power_l1"]["value"] == pytest.approx(460.0)
    assert result["pcc_apparent_power_l2"]["value"] == pytest.approx(660.0)
    assert result["pcc_calculated_pf_l2"]["value"] == pytest.approx(-250.0 / 660.0)


def test_new_quantities_have_complete_authoritative_provenance():
    result = derived(_rows(u=230.0, i=2.0, p=300.0))
    required = {
        "origin", "quantity", "formula", "location", "source_location",
        "assumption", "sources", "source_qualifications", "source_qualified",
        "calculation_eligibility", "calculation_version", "estimated",
        "estimate_status", "calculated", "calculation_origin",
        "semantic_status", "validation_status",
    }
    for key in ("inverter_estimated_reactive_power_l1",
                "pcc_voltage_estimated_l1", "pcc_apparent_power_l1",
                "pcc_calculated_pf_l1", "pcc_non_active_power_l1",
                "pcc_estimated_reactive_power_l1"):
        entry = result[key]
        assert required <= set(entry), (key, required - set(entry))
        assert entry["calculation_version"] == \
            "ari-sofar-calculations/0.8.3.1"
        assert entry["sources"]
        for source in entry["sources"]:
            for field in ("measurement_id", "name", "channel", "raw_address",
                          "register_address", "value", "unit",
                          "response_received_at", "capability_status",
                          "semantic_status", "validation_status"):
                assert field in source, (key, field)
        assert entry["source_qualifications"]
        assert entry["source_qualified"] is False
    voltage = result["pcc_voltage_estimated_l1"]
    assert voltage["topology_applicability"]["applicable"] is True
    assert voltage["topology_applicability"]["operating_state"] == 2
    assert voltage["topology_applicability"]["reason"] == \
        "inverter_operating_state_grid_connected_within_freshness"
    assert voltage["topology_applicability"]["state_relation"] == "same_cycle"
    assert voltage["topology_applicability"]["state_age_seconds"] == pytest.approx(0.0)
    assert voltage["topology_applicability"]["max_state_age_seconds"] == 60.0
    assert voltage["topology_applicability"]["state_observed_at"] == \
        voltage["topology_applicability"]["response_received_at"]
    state_source = next(source for source in voltage["sources"]
                        if source["name"] == "inverter_operating_state")
    assert state_source["measurement_id"] == \
        voltage["topology_applicability"]["measurement_id"]
    assert voltage["source_location"]
    assert voltage["location"] == "PCC L1"
    assert voltage["assumption"] == (
        "Experimental approximation U_PCC,phase_est ≈ U_INV,phase: assumes the "
        "inverter and PCC are connected to the same synchronized grid-connected "
        "electrical network, phase identity/assignment is established, and the "
        "voltage difference due to cable/grid impedance, local load current, "
        "operating condition, averaging intervals or measurement accuracy is "
        "sufficiently small. Not validated for all operating conditions or "
        "EPS/off-grid operation; magnitude only, phase displacement not measured.")


def _i16(value):
    return value & 0xFFFF


class ReconstructionTransport:
    def __init__(self, *, u=2300, i=200, p_word=30, pcc_i=200,
                 pcc_p_word=30, state=2, fail_ac=False):
        self.values = (u, i, p_word, pcc_i, pcc_p_word, state)
        self.fail_ac = fail_ac

    def read_holding_registers(self, address, count):
        if address == 0x0480:
            if self.fail_ac:
                raise TimeoutError("synthetic AC communication failure")
            u, i, p_word, pcc_i, pcc_p_word, _state = self.values
            words = [0] * count
            words[:4] = [0xFFFF] * 4
            words[4] = 5000
            words[13], words[14], words[15] = u, i, _i16(p_word)
            words[18], words[19] = pcc_i, _i16(pcc_p_word)
            words[24], words[25], words[26] = 2295, 150, 20
            words[35], words[36], words[37] = 2310, 100, 10
            return words
        if address == 0x0404:
            return [self.values[5]]
        return [0] * count

    def disconnect(self):
        pass


def build_reconstruction_store(path):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="reconstructed", name="RECONSTRUCTED SYNTHETIC",
                     catalogue="sofar_hyd_g3_v03", address="SET_LOCALLY")
    store = Store(path)
    now = datetime.now(timezone.utc)
    start = now - timedelta(seconds=50)
    definitions = [
        # (time offset, u, i, p_word, pcc_i, pcc_p_word, state, fail_ac)
        (0, 2300, 200, 30, 200, 30, 2, False),     # L1: S=460, P=300
        (20, 2300, 100, 0, 200, 0, 2, False),      # gap at 10 s (no cycle)
        (40, 2300, 200, 46, 200, 46, 8, False),    # EPS-like state 8 -> withheld
        (45, 2300, 200, 30, 200, 30, 2, True),     # failed AC block -> marker only
    ]
    for offset, u, i, p_word, pcc_i, pcc_p_word, state, fail_ac in definitions:
        cycle_id, _, _ = acquire_cycle(
            device,
            ReconstructionTransport(u=u, i=i, p_word=p_word, pcc_i=pcc_i,
                                    pcc_p_word=pcc_p_word, state=state,
                                    fail_ac=fail_ac),
            catalogue, store)
        at = start + timedelta(seconds=offset)
        with store.db:
            store.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute(
                "UPDATE blocks SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute(
                "UPDATE measurements SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
    return store, device, catalogue, start, now


def _build_scheduled_store(path, device, catalogue, schedule):
    """Build exact synthetic cycles with/without a state request at offsets.

    ``schedule`` entries are ``(offset_seconds, state_code_or_None)``. Cycles
    with ``None`` acquire only the essential electrical blocks (no state
    request), matching separately scheduled/deferred operating-state cadence.
    """
    store = Store(path)
    start = datetime.now(timezone.utc) - timedelta(seconds=300)
    cycles = []
    for offset, state in schedule:
        transport = ReconstructionTransport(state=2 if state is None else state)
        kwargs = {"optional_schedulers": []} if state is None else {}
        cycle_id, _, _ = acquire_cycle(
            device, transport, catalogue, store, **kwargs)
        at = (start + timedelta(seconds=offset)).isoformat()
        with store.db:
            store.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (at, at, cycle_id))
            store.db.execute(
                "UPDATE blocks SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
            store.db.execute(
                "UPDATE measurements SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
        cycles.append((offset, cycle_id))
    return store, start, cycles


def test_prior_operating_state_freshness_continuity_and_stale_withholding(tmp_path):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="reconstructed-freshness", name="FRESHNESS SYNTHETIC",
                     catalogue="sofar_hyd_g3_v03", address="SET_LOCALLY")
    database = tmp_path / "freshness.sqlite"
    schedule = [
        (0, 2),     # valid state observation
        (5, None),  # reuse prior state (age 5 s)
        (15, None), # continuous between state observations
        (30, None),
        (59, None), # just inside 60 s bound
        (61, None), # stale -> withheld
        (70, 2),    # new valid state observation
        (75, None), # reuse new prior state
        (140, None),# stale -> withheld
    ]
    store, start, cycles = _build_scheduled_store(
        database, device, catalogue, schedule)
    state_ids = {}
    for offset, cycle_id in cycles:
        row = store.db.execute(
            "SELECT measurement_id FROM measurements WHERE cycle_id=? "
            "AND name='inverter_operating_state'", (cycle_id,)).fetchone()
        if row:
            state_ids[offset] = row[0]
    store.close()

    queries = EvidenceQueries(database)
    for offset, cycle_id in cycles:
        result = queries.cycle(device.id, cycle_id)["derived"]
        voltage = result["pcc_voltage_estimated_l1"]
        if offset in (61, 140):
            assert voltage["value"] is None
            assert voltage["withheld"] is True
            assert voltage["withheld_reason"] == "operating_state_stale"
            assert voltage["withheld_category"] == "stale_state"
            topology = voltage["topology_applicability"]
            assert topology["applicable"] is False
            assert topology["state_age_seconds"] == pytest.approx(float(offset - (0 if offset == 61 else 70)))
            assert topology["max_state_age_seconds"] == 60.0
            assert "60" in voltage["withheld_detail"]
            for key in ("pcc_apparent_power_l1", "pcc_calculated_pf_l1",
                        "pcc_non_active_power_l1",
                        "pcc_estimated_reactive_power_l1"):
                assert result[key]["value"] is None
                assert result[key]["withheld_reason"] == "operating_state_stale"
                assert result[key]["withheld_category"] == "stale_state"
        else:
            expected_state_offset = 0 if offset <= 59 else 70
            expected_age = float(offset - expected_state_offset)
            assert voltage["value"] == pytest.approx(230.0)
            assert result["pcc_apparent_power_l1"]["value"] == pytest.approx(460.0)
            assert result["pcc_calculated_pf_l1"]["value"] == pytest.approx(300.0 / 460.0)
            assert result["pcc_non_active_power_l1"]["value"] == pytest.approx(
                (460.0 ** 2 - 300.0 ** 2) ** 0.5)
            topology = voltage["topology_applicability"]
            assert topology["applicable"] is True
            assert topology["reason"] == \
                "inverter_operating_state_grid_connected_within_freshness"
            assert topology["state_age_seconds"] == pytest.approx(expected_age)
            assert topology["max_state_age_seconds"] == 60.0
            assert topology["measurement_id"] == state_ids[expected_state_offset]
            assert topology["state_relation"] == (
                "same_cycle" if offset == expected_state_offset
                else "prior_observation")
            assert topology["state_observed_at"] == \
                topology["response_received_at"]
            state_source = next(source for source in voltage["sources"]
                                if source["name"] == "inverter_operating_state")
            assert state_source["measurement_id"] == state_ids[expected_state_offset]
            assert state_source["response_received_at"] == topology["state_observed_at"]
            assert state_source["value"] == 2

    begin = (start - timedelta(seconds=1)).isoformat()
    end = (start + timedelta(seconds=200)).isoformat()
    series = queries.calculated_series(
        device.id, "pcc_voltage_estimated_l1", begin, end, 100,
        catalogue_id=catalogue.id, catalogue_version=catalogue.version)
    valid_offsets = [0, 5, 15, 30, 59, 70, 75]
    assert len(series["samples"]) == len(valid_offsets)
    assert [sample["response_received_at"] for sample in series["samples"]] == \
        [(start + timedelta(seconds=offset)).isoformat()
         for offset in valid_offsets]
    assert [sample["value"] for sample in series["samples"]] == \
        pytest.approx([230.0] * len(valid_offsets))
    # Every historical sample uses the state at/before its own cycle, never latest.
    assert series["samples"][0]["sources"][-1]["measurement_id"] == state_ids[0]
    assert series["samples"][4]["sources"][-1]["measurement_id"] == state_ids[0]
    assert series["samples"][4]["derivation"]["topology_applicability"][
        "state_age_seconds"] == pytest.approx(59.0)
    assert series["samples"][5]["sources"][-1]["measurement_id"] == state_ids[70]
    assert series["samples"][6]["sources"][-1]["measurement_id"] == state_ids[70]
    assert series["samples"][6]["derivation"]["topology_applicability"][
        "state_relation"] == "prior_observation"


def test_historical_state_never_substitutes_future_or_incompatible_state(tmp_path):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="reconstructed-history-state",
                     name="STATE HISTORY SYNTHETIC",
                     catalogue="sofar_hyd_g3_v03", address="SET_LOCALLY")
    database = tmp_path / "state-history.sqlite"
    schedule = [
        (0, None),  # no state at or before cycle
        (5, None),  # future state at 10 s must not be substituted backwards
        (10, 2),    # grid-connected
        (20, 8),    # known incompatible state must withhold
        (25, None), # latest state is still incompatible; do not fall back to 10 s
    ]
    store, start, cycles = _build_scheduled_store(
        database, device, catalogue, schedule)
    store.close()
    queries = EvidenceQueries(database)
    expected = {
        0: ("operating_state_not_present", "topology_restriction", None),
        5: ("operating_state_not_present", "topology_restriction", None),
        10: (None, None, 2.0),
        20: ("not_documented_grid_connected_state", "topology_restriction", 8.0),
        25: ("not_documented_grid_connected_state", "topology_restriction", 8.0),
    }
    for offset, cycle_id in cycles:
        result = queries.cycle(device.id, cycle_id)["derived"]
        voltage = result["pcc_voltage_estimated_l1"]
        reason, category, state_value = expected[offset]
        if reason is None:
            assert voltage["value"] == pytest.approx(230.0)
            assert voltage["topology_applicability"]["operating_state"] == 2.0
        else:
            assert voltage["value"] is None
            assert voltage["withheld"] is True
            assert voltage["withheld_reason"] == reason
            assert voltage["withheld_category"] == category
            topology = voltage["topology_applicability"]
            assert topology["applicable"] is False
            if state_value is not None:
                assert topology["operating_state"] == state_value
                assert topology["state_age_seconds"] == pytest.approx(
                    float(offset - (20 if offset >= 20 else 0)))
        assert result["pcc_apparent_power_l1"]["withheld_reason"] == reason \
            if reason else result["pcc_apparent_power_l1"]["value"] == pytest.approx(460.0)
    begin = (start - timedelta(seconds=1)).isoformat()
    end = (start + timedelta(seconds=60)).isoformat()
    series = queries.calculated_series(
        device.id, "pcc_voltage_estimated_l1", begin, end, 100,
        catalogue_id=catalogue.id, catalogue_version=catalogue.version)
    assert [sample["value"] for sample in series["samples"]] == [pytest.approx(230.0)]
    latest = queries.latest(device.id)
    latest_pcc = latest["derived"]["pcc_voltage_estimated_l1"]
    assert latest_pcc["value"] is None
    assert latest_pcc["withheld_reason"] == "not_documented_grid_connected_state"
    assert latest_pcc["withheld_category"] == "topology_restriction"


@pytest.mark.parametrize("profile", ["inverter_home", "inverter_lab"])
def test_both_installation_profiles_reconstruct_with_prior_state(tmp_path, profile):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v03.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), profile)
    device = replace(base, id=f"synthetic-{profile}", name=f"SYNTHETIC {profile}",
                     catalogue="sofar_hyd_g3_v03", address="SET_LOCALLY",
                     enabled=True)
    database = tmp_path / f"{profile}.sqlite"
    store, start, cycles = _build_scheduled_store(
        database, device, catalogue, [(0, 2), (12, None), (24, None)])
    store.close()
    queries = EvidenceQueries(database)
    for offset, cycle_id in cycles:
        derived_result = queries.cycle(device.id, cycle_id)["derived"]
        assert derived_result["pcc_voltage_estimated_l1"]["value"] == pytest.approx(230.0)
        assert derived_result["pcc_apparent_power_l1"]["value"] == pytest.approx(460.0)
        assert derived_result["pcc_calculated_pf_l1"]["value"] == pytest.approx(
            300.0 / 460.0)
        assert derived_result["pcc_non_active_power_l1"]["value"] == pytest.approx(
            (460.0 ** 2 - 300.0 ** 2) ** 0.5)
        assert derived_result["pcc_estimated_reactive_power_l1"]["value"] == \
            pytest.approx((460.0 ** 2 - 300.0 ** 2) ** 0.5)
        topology = derived_result["pcc_voltage_estimated_l1"][
            "topology_applicability"]
        assert topology["state_age_seconds"] == pytest.approx(float(offset))
        assert topology["applicable"] is True


def test_historical_reconstruction_uses_exact_recorded_block_sources(tmp_path):
    store, device, catalogue, start, now = build_reconstruction_store(
        tmp_path / "history.sqlite")
    store.close()
    queries = EvidenceQueries(tmp_path / "history.sqlite")
    begin = (now - timedelta(minutes=1)).isoformat()
    end = (now + timedelta(minutes=1)).isoformat()
    # Latest cycle has a failed AC block; history still reconstructs each exact
    # successful AC block from its own stored measurements and state.
    for channel, expected in (
        ("pcc_voltage_estimated_l1", [230.0, 230.0]),
        ("pcc_apparent_power_l1", [460.0, 460.0]),
        ("pcc_calculated_pf_l1", [300.0 / 460.0, 0.0]),
        ("pcc_non_active_power_l1", [(460.0 ** 2 - 300.0 ** 2) ** 0.5, 460.0]),
        ("pcc_estimated_reactive_power_l1",
         [(460.0 ** 2 - 300.0 ** 2) ** 0.5, 460.0]),
        ("inverter_estimated_reactive_power_l1",
         [(460.0 ** 2 - 300.0 ** 2) ** 0.5, 230.0, 0.0]),
    ):
        result = queries.calculated_series(
            device.id, channel, begin, end, 20,
            catalogue_id=catalogue.id, catalogue_version=catalogue.version)
        assert [sample["value"] for sample in result["samples"]] == \
            pytest.approx(expected)
        expected_count = 3 if channel.startswith("inverter_") else 2
        assert len(result["samples"]) == expected_count  # EPS state and failed block omitted
        for sample in result["samples"]:
            assert sample["series_calculated"] is True
            assert sample["sources"]
            assert sample["derivation"]["calculation_version"] == \
                "ari-sofar-calculations/0.8.3.1"
            # Response time is the exact recorded AC block time.
            assert sample["response_received_at"] in {
                (start + timedelta(seconds=offset)).isoformat()
                for offset in (0, 20, 40, 45)}
    failures = queries.series_failures(
        device.id, "pcc_estimated_reactive_power_l1", begin, end)
    assert any("communication_error" in marker["reason"]
               for marker in failures["markers"])

    # Missing cycles are not interpolated or synthesized, and the historical
    # calculation uses each cycle's own source measurement IDs.
    with queries.connect() as db:
        first_cycle = db.execute(
            "SELECT cycle_id FROM cycles WHERE device_id=? ORDER BY started_at LIMIT 1",
            (device.id,)).fetchone()[0]
        source_ids = {
            row["measurement_id"]
            for row in db.execute(
                "SELECT measurement_id FROM measurements WHERE cycle_id=? AND name IN "
                "('ac_voltage_l1','inverter_current_l1','inverter_active_power_l1',"
                "'pcc_current_l1','pcc_active_power_l1','inverter_operating_state')",
                (first_cycle,))
        }
    result = queries.calculated_series(
        device.id, "inverter_estimated_reactive_power_l1", begin, end, 20,
        catalogue_id=catalogue.id, catalogue_version=catalogue.version)
    assert len(result["samples"]) == 3
    first = result["samples"][0]
    assert first["cycle_id"] == first_cycle
    assert {source["measurement_id"] for source in first["sources"]} <= source_ids
    assert first["sources"][0]["response_received_at"] == \
        (start + timedelta(seconds=0)).isoformat()


def test_export_calculated_layer_full_precision_and_old_layers_unchanged(tmp_path):
    database = tmp_path / "export.sqlite"
    store, device, catalogue, start, now = build_reconstruction_store(database)
    old_decoded = io.StringIO()
    store.export_csv(device.id, old_decoded)
    assert "original_register_words" in old_decoded.getvalue()
    jsonl = io.StringIO()
    store.export_calculated_jsonl(device.id, jsonl)
    records = [json.loads(line) for line in jsonl.getvalue().splitlines()]
    assert records
    channel_records = [record for record in records
                       if record["channel"] == "inverter_estimated_reactive_power_l1"]
    assert len(channel_records) == 3
    mixed = max(channel_records, key=lambda record: record["value"] or 0)
    expected = (460.0 ** 2 - 300.0 ** 2) ** 0.5
    assert mixed["value"] == expected  # full precision round-trip
    assert mixed["unit"] == "var"
    assert mixed["origin"] == "calculated_estimate"
    assert mixed["estimated"] is True
    assert mixed["formula"] == "|Q|_est ≈ √(S² − P²)"
    assert mixed["sources"]
    assert all("measurement_id" in source and "raw_address" in source
               for source in mixed["sources"])
    pcc_records = [record for record in records
                   if record["channel"] == "pcc_voltage_estimated_l1"]
    assert len(pcc_records) == 2
    assert pcc_records[0]["calculated"] is False
    assert pcc_records[0]["estimated"] is True
    assert pcc_records[0]["origin"] == "estimated"
    assert pcc_records[0]["derivation"]["topology_applicability"]["applicable"] is True
    csv_output = io.StringIO()
    store.export_calculated_csv(device.id, csv_output)
    rows = list(csv.DictReader(io.StringIO(csv_output.getvalue())))
    assert any(row["channel"] == "pcc_apparent_power_l1" and
               row["estimated"] == "True" for row in rows)
    assert any(row["channel"] == "inverter_estimated_reactive_power_l1"
               for row in rows)

    async def check():
        settings = Settings(str(database), "", (device,))
        app = create_app(settings, {device.id: catalogue}, database,
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            params = {"device": device.id,
                      "start": (start - timedelta(minutes=1)).isoformat(),
                      "end": (now + timedelta(minutes=1)).isoformat(),
                      "layer": "calculated", "format": "jsonl"}
            response = await client.get("/api/v1/export", params=params)
            assert response.status == 200
            body = [json.loads(line) for line in (await response.text()).splitlines()]
            assert any(record["channel"] == "pcc_apparent_power_l1"
                       for record in body)
            params["format"] = "csv"
            csv_response = await client.get("/api/v1/export", params=params)
            assert csv_response.status == 200
            assert "source_qualifications_json" in await csv_response.text()
            # New calculated history channels are accepted by the series route.
            series = await (await client.get(
                f"/api/v1/devices/{device.id}/history/series",
                params={"channel": "pcc_estimated_reactive_power_l1",
                        "start": (now - timedelta(minutes=1)).isoformat(),
                        "end": (now + timedelta(minutes=1)).isoformat()})).json()
            assert len(series["samples"]) == 2
            assert series["samples"][0]["location"] == "PCC L1"
            latest = await (await client.get(
                f"/api/v1/devices/{device.id}/latest")).json()
            cycle = await (await client.get(
                f"/api/v1/devices/{device.id}/cycles/"
                f"{latest['cycle']['cycle_id']}")).json()
            assert latest["derived"] == cycle["derived"]
    asyncio.run(check())
    store.close()


def test_calculated_export_matches_storage_cli_and_is_selectable(tmp_path):
    database = tmp_path / "cli-export.sqlite"
    store, device, catalogue, start, now = build_reconstruction_store(database)
    storage_jsonl = io.StringIO()
    storage_csv = io.StringIO()
    store.export_calculated_jsonl(device.id, storage_jsonl)
    store.export_calculated_csv(device.id, storage_csv)
    store.close()
    config = (ROOT / "config.example.toml").read_text().replace(
        'database = "ari-sofar.sqlite"', f'database = "{database}"')
    # Add the synthetic device identity used by the fixture for CLI export.
    config += f'''
[[devices]]
id = "{device.id}"
name = "{device.name}"
address = "192.0.2.44"
logger_serial = "SYNTHETICCLI"
catalogue = "sofar_hyd_g3_v03"
'''
    config_path = tmp_path / "config.toml"
    config_path.write_text(config)
    from ari_sofar.cli import main
    output = tmp_path / "calculated.jsonl"
    assert main(["--config", str(config_path), "export", "--device", device.id,
                 "--calculated", "--format", "jsonl", "--output", str(output)]) == 0
    assert output.read_text() == storage_jsonl.getvalue()
    records = [json.loads(line) for line in output.read_text().splitlines()]
    assert any(record["channel"] == "pcc_voltage_estimated_l1"
               for record in records)
    assert all(record["calculation_version"] == "ari-sofar-calculations/0.8.3.1"
               for record in records)
