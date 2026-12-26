"""Focused backend tests for read-only Battery Energy Balance calculations."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.web.energy_balance import (
    BALANCE_CONTRACT, combine_power, compute_energy_balance,
    extract_inverter_power, extract_pcu_modules, summarize_soc_samples,
)
from test_interactive_control import _service


def _ascii_words(text):
    data = text.encode("ascii").ljust(20, b"\x00")[:20]
    return [(data[index] << 8) | data[index + 1]
            for index in range(0, 20, 2)]


NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _meas(name, value, unit="W", *, offset_s=0.0, fresh=True):
    stamp = (NOW - timedelta(seconds=offset_s)).isoformat()
    return {
        "name": name, "value": value, "unit": unit,
        "response_received_at": stamp, "recorded_at": stamp,
        "request_started_at": stamp,
        "communication_outcome": "success", "decode_outcome": "success",
        "fresh": fresh, "semantic_status": "documented_unverified",
    }


def test_inverter_and_combined_power_require_fresh_aligned_verified_modules():
    latest = {"measurements": [
        _meas("battery1_power", 100.0),
        _meas("battery1_voltage", 400.0, "V"),
        _meas("battery1_current", 0.25, "A"),
        _meas("pcu_module_1_lv_power_w", 40.0, "W", fresh=False),
        _meas("pcu_module_2_lv_power_w", 50.0, "W", fresh=False),
    ]}
    inverter = extract_inverter_power(latest, NOW)
    assert inverter["reported_power_w"]["value"] == 100.0
    assert inverter["calculated_vi_w"]["value"] == 100.0
    # Last-verified historical module values are never combined as live.
    modules = extract_pcu_modules(None, latest, NOW)
    combined = combine_power(inverter, modules)
    assert combined["combined_pcu_low_side_power_w"]["available"] is False
    assert combined["apparent_power_residual_w"]["available"] is False
    assert "module_not_fresh" in combined[
        "combined_pcu_low_side_power_w"]["reason"]

    # Live, identity-verified, aligned dual-PCU captures permit combination.
    raw = {
        "pcu_dual": {"enabled": True,
                     "restoration": {"required": False, "verified": True},
                     "modules": {
            "1": {
                "fresh": True, "captured_at": NOW.isoformat(),
                "data": {
                    "identity": {"module_id": 1, "serial_ascii": "ARI-PCU-0001"},
                    "state_temperature": {"state_code": 2},
                    "electrical": {"lv_voltage_v": 53.3, "lv_current_a": 0.1,
                                   "lv_power_w": 40.0},
                    "calculated_lv_vi_w": 5.33,
                },
                "raw_blocks": {
                    "identity": {"outcome": "success",
                                 "raw_words": [1] + _ascii_words("ARI-PCU-0001"),
                                 "response_received_at": NOW.isoformat()},
                    "state_temperature": {"outcome": "success", "raw_words": [2, 21, 20],
                                          "response_received_at": NOW.isoformat()},
                    "electrical": {"outcome": "success", "raw_words": [3990, 533, 1, 4],
                                   "response_received_at": NOW.isoformat()},
                },
            },
            "2": {
                "fresh": True, "captured_at": (NOW - timedelta(seconds=2)).isoformat(),
                "data": {
                    "identity": {"module_id": 2, "serial_ascii": "ARI-PCU-0002"},
                    "state_temperature": {"state_code": 2},
                    "electrical": {"lv_voltage_v": 53.5, "lv_current_a": 0.2,
                                   "lv_power_w": 60.0},
                    "calculated_lv_vi_w": 10.7,
                },
                "raw_blocks": {
                    "identity": {"outcome": "success",
                                 "raw_words": [2] + _ascii_words("ARI-PCU-0002"),
                                 "response_received_at": NOW.isoformat()},
                    "state_temperature": {"outcome": "success", "raw_words": [2, 24, 25],
                                          "response_received_at": NOW.isoformat()},
                    "electrical": {"outcome": "success",
                                   "raw_words": [4009, 535, 2, 6],
                                   "response_received_at": (NOW - timedelta(seconds=2)).isoformat()},
                },
            },
        }},
    }
    modules = extract_pcu_modules(raw, {"measurements": []}, NOW)
    assert modules[1]["identity_verified"] is True
    assert modules[2]["identity_verified"] is True
    assert modules[1]["low_side_power_w"]["available"] is True
    combined = combine_power(inverter, modules)
    assert combined["combined_pcu_low_side_power_w"]["value"] == 100.0
    assert combined["combined_calculated_lv_vi_w"]["value"] == 16.03
    assert combined["apparent_power_residual_w"]["value"] == 0.0
    assert "not conversion loss" in combined[
        "apparent_power_residual_w"]["interpretation"]

    # Skew or identity mismatch withholds combination and residual explicitly.
    raw["pcu_dual"]["modules"]["2"]["captured_at"] = (
        NOW - timedelta(seconds=12)).isoformat()
    raw["pcu_dual"]["modules"]["2"]["raw_blocks"]["electrical"][
        "response_received_at"] = (NOW - timedelta(seconds=12)).isoformat()
    skewed = extract_pcu_modules(raw, {"measurements": []}, NOW)
    skewed_combined = combine_power(inverter, skewed)
    assert skewed_combined["combined_pcu_low_side_power_w"]["available"] is False
    assert "timestamps_not_aligned" in skewed_combined[
        "combined_pcu_low_side_power_w"]["reason"]
    raw["pcu_dual"]["modules"]["2"]["raw_blocks"]["identity"]["raw_words"] = \
        [1] + _ascii_words("ARI-PCU-0001")
    raw["pcu_dual"]["modules"]["2"]["data"]["identity"]["module_id"] = 1
    raw["pcu_dual"]["modules"]["2"]["captured_at"] = NOW.isoformat()
    raw["pcu_dual"]["modules"]["2"]["raw_blocks"]["electrical"][
        "response_received_at"] = NOW.isoformat()
    bad_identity = extract_pcu_modules(raw, {"measurements": []}, NOW)
    assert bad_identity[2]["identity_verified"] is False
    assert combine_power(inverter, bad_identity)[
        "combined_pcu_low_side_power_w"]["available"] is False


def test_energy_balance_uses_aligned_common_bucket_deltas_and_never_bridges_gaps():
    start = NOW - timedelta(hours=1)
    end = NOW
    base = start.replace(second=0, microsecond=0)
    samples = []
    for minute in range(0, 55, 5):
        stamp_dt = base + timedelta(minutes=minute)
        stamp = stamp_dt.isoformat()
        interval_end = (stamp_dt + timedelta(seconds=300)).isoformat()
        for channel, delta in (
                ("integrated_battery_net_wh", 10.0),
                ("integrated_pcu_1_lv_net_wh", 4.0),
                ("integrated_pcu_2_lv_net_wh", 3.0)):
            # Cumulative value is deliberately unrelated to the per-bucket delta.
            samples.append({
                "name": channel, "recorded_at": stamp,
                "delta_start_at": stamp, "delta_end_at": interval_end,
                "value": 100000.0 + minute, "delta_wh": delta,
                "covered_seconds": 300.0, "gap_count": 0,
                "quality": "complete", "sample_count": 300,
                "fresh": True, "outcome": "success",
            })
    inverter = extract_inverter_power({"measurements": []}, NOW)
    result = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=samples,
        soc={"available": True, "value": 2.0, "unit": "pp"},
        source={"snapshot": "synthetic"})
    energy = result["energy"]
    assert energy["integrated_inverter_battery_net_wh"]["value"] == 110.0
    assert energy["integrated_pcu_1_lv_net_wh"]["value"] == 44.0
    assert energy["integrated_pcu_2_lv_net_wh"]["value"] == 33.0
    assert energy["combined_pcu_lv_net_wh"]["value"] == 77.0
    assert energy["apparent_energy_residual_wh"]["value"] == 33.0
    assert "not confirmed conversion loss" in energy[
        "apparent_energy_residual_wh"]["interpretation"]
    assert energy["combined_pcu_lv_net_wh"]["aligned_buckets"] == 11
    assert energy["combined_pcu_lv_net_wh"]["coverage_fraction"] == 0.9167
    assert "different periods" in energy[
        "combined_pcu_lv_net_wh"]["integration_basis"]

    # Removing PCU 2 makes combined/residual unavailable, not partially summed.
    no_pcu2 = [sample for sample in samples
               if sample["name"] != "integrated_pcu_2_lv_net_wh"]
    result2 = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=no_pcu2,
        soc={"available": False, "reason": "insufficient_soc_coverage",
             "value": None, "unit": "pp"},
        source={"snapshot": "synthetic"})
    assert result2["energy"]["combined_pcu_lv_net_wh"]["available"] is False
    assert "history_unavailable:integrated_pcu_2_lv_net_wh" in \
        result2["energy"]["combined_pcu_lv_net_wh"]["reason"]
    assert result2["energy"]["apparent_energy_residual_wh"]["available"] is False

    # Misaligned buckets and insufficient coverage are withheld.
    misaligned = list(no_pcu2)
    for minute in range(0, 55, 5):
        shifted = base + timedelta(minutes=minute + 1)
        misaligned.append({
            "name": "integrated_pcu_2_lv_net_wh",
            "recorded_at": shifted.isoformat(),
            "delta_start_at": shifted.isoformat(),
            "delta_end_at": (shifted + timedelta(seconds=300)).isoformat(),
            "delta_wh": 3.0, "covered_seconds": 300.0,
            "gap_count": 0, "quality": "complete", "sample_count": 300,
        })
    low_coverage = [dict(sample, covered_seconds=10.0) for sample in samples]
    result3 = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=low_coverage,
        soc={"available": False, "reason": "insufficient_soc_coverage",
             "value": None, "unit": "pp"}, source={})
    assert result3["energy"]["integrated_inverter_battery_net_wh"][
        "available"] is False
    assert "insufficient_coverage" in result3["energy"][
        "integrated_inverter_battery_net_wh"]["reason"]


def test_soc_change_requires_coverage_and_computes_aligned_first_last():
    start = NOW - timedelta(hours=1)
    end = NOW
    samples = [
        {"value": 70.0, "first_value": 70.0, "last_value": 71.0,
         "recorded_at": (start + timedelta(minutes=1)).isoformat(),
         "covered_seconds": 60.0, "quality": "complete"},
        {"value": 72.0, "first_value": 71.0, "last_value": 74.0,
         "recorded_at": (start + timedelta(minutes=2)).isoformat(),
         "covered_seconds": 60.0, "quality": "complete"},
    ]
    summary = summarize_soc_samples(samples, start, end)
    # Coverage is 120 s / 3600 s = 0.033 -> unavailable.
    assert summary["available"] is False
    assert "insufficient_soc_coverage" in summary["reason"]
    many = []
    for minute in range(50):
        many.append({
            "value": 70.0 + minute * 0.1,
            "first_value": 70.0 + minute * 0.1,
            "last_value": 70.0 + minute * 0.1,
            "recorded_at": (start + timedelta(minutes=minute)).isoformat(),
            "covered_seconds": 60.0, "quality": "complete",
        })
    summary = summarize_soc_samples(many, start, end)
    assert summary["available"] is True
    assert summary["value"] >= 4.9
    assert summary["coverage_fraction"] >= 0.8


def test_battery_energy_balance_route_read_only_and_explicit_unavailable(tmp_path):
    app, home, lab, production = _service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get(
                f"/api/v1/devices/{lab.id}/battery-energy-balance?window_s=900")
            assert response.status == 200
            payload = await response.json()
            assert payload["contract"] == BALANCE_CONTRACT
            assert payload["read_only"] is True
            assert payload["physical_write_capability"] is False
            assert payload["additional_modbus_requests"] is False
            assert "instantaneous" in payload and "energy" in payload
            assert payload["instantaneous"]["inverter_reported_battery_power_w"]
            assert payload["instantaneous"]["combined_pcu_low_side_power_w"][
                "available"] is False
            for key in ("integrated_inverter_battery_net_wh",
                        "integrated_pcu_1_lv_net_wh",
                        "integrated_pcu_2_lv_net_wh",
                        "combined_pcu_lv_net_wh",
                        "apparent_energy_residual_wh"):
                row = payload["energy"][key]
                assert row["available"] is False
                assert row["value"] is None
                assert row["reason"]
            assert "soc_change_pp" in payload["energy"]
            assert any("No additional Modbus requests" in text
                       for text in payload["limitations"])
        finally:
            await client.close()

    asyncio.run(run())


def test_pcu_automatic_restoration_and_persisted_qualification_parity():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

    def module_entry(module_id, serial):
        raw_identity = [module_id] + _ascii_words(serial)
        return {
            "fresh": True, "captured_at": now.isoformat(),
            "data": {
                "identity": {"module_id": module_id,
                             "serial_ascii": serial},
                "state_temperature": {"state_code": 2},
                "electrical": {"lv_voltage_v": 53.3, "lv_current_a": 0.1,
                               "lv_power_w": 40.0},
                "calculated_lv_vi_w": 5.33,
            },
            "raw_blocks": {
                "identity": {"outcome": "success",
                             "raw_words": raw_identity,
                             "response_received_at": now.isoformat()},
                "state_temperature": {
                    "outcome": "success", "raw_words": [2, 21, 20],
                    "response_received_at": now.isoformat()},
                "electrical": {
                    "outcome": "success", "raw_words": [3990, 533, 1, 4],
                    "response_received_at": now.isoformat()},
            },
        }

    snapshot = {
        "pcu_dual": {
            "enabled": True,
            "restoration": {"required": True, "verified": False},
            "modules": {"1": module_entry(1, "ARI-PCU-0001"),
                        "2": module_entry(2, "ARI-PCU-0002")},
        },
        "pcu_dual_last_verified": {
            "module": 2, "selector": 2,
            "captured_at": now.isoformat(),
            "identity": {"module_id": 2, "serial_ascii": "ARI-PCU-0002",
                         "outcome": "success",
                         "raw_words": [2] + _ascii_words("ARI-PCU-0002")},
            "state_temperature": {"outcome": "success",
                                  "raw_words": [2, 24, 25]},
            "electrical": {"outcome": "success",
                           "raw_words": [4009, 535, 2, 6],
                           "lv_voltage_v": 53.5, "lv_current_a": 0.2,
                           "lv_power_w": 60.0, "calculated_lv_vi_w": 10.7},
            # Missing restoration evidence -> not qualified.
        },
    }
    modules = extract_pcu_modules(snapshot, {"measurements": []}, now)
    assert modules[1]["fresh"] is False
    assert modules[2]["fresh"] is False
    assert "persisted" not in modules[2]["source"] or \
        modules[2]["source"] == "omarchy_pcu_dual"
    assert "omarchy_pcu_dual_last_verified" not in {
        modules.get(1, {}).get("source"), modules.get(2, {}).get("source")}
    combined = combine_power(
        extract_inverter_power({"measurements": []}, now), modules)
    assert combined["combined_pcu_low_side_power_w"]["available"] is False

    # Persisted capture gets qualified only with restoration verified (and is
    # used when no live automatic capture supersedes it, e.g. after restart).
    qualified = {
        **snapshot,
        "pcu_dual_last_verified": {
            **snapshot["pcu_dual_last_verified"],
            "restoration": {"restoration_required": False,
                            "restoration_verified": True},
        },
    }
    qualified.pop("pcu_dual")
    modules2 = extract_pcu_modules(qualified, {"measurements": []}, now)
    assert modules2[2]["source"] == "omarchy_pcu_dual_last_verified"
    assert modules2[2]["fresh"] is False
    assert modules2[2]["freshness"] == "last_verified"
    assert modules2[2]["identity_verified"] is True


def test_selected_pcu_old_selector_check_withheld_even_with_serial_summary():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    latest = {"measurements": [
        _meas("pcu_selector", 1, "code"),
        _meas("pcu_selected_lv_voltage_v", 53.3, "V"),
        _meas("pcu_selected_lv_current_a", 0.1, "A"),
        _meas("pcu_selected_lv_power_w", 100.0, "W"),
    ]}
    snapshot = {
        "blocks": {
            "pcu_selector": {
                "name": "pcu_selector", "address": 0x6044, "count": 1,
                "outcome": "success", "fresh": True, "raw_words": [1],
                "selector_check": {
                    "consistent": True, "before_raw": [1], "after_raw": [1]},
                "response_received_at": now.isoformat(),
            },
        },
        "pcu_investigation_last_verified": {
            "modules": {"1": {"module_id": 1,
                              "serial_ascii": "ARI-PCU-0001",
                              "identity": {"module_id": 1,
                                           "serial_ascii": "ARI-PCU-0001"}}},
        },
    }
    modules = extract_pcu_modules(snapshot, latest, now)
    assert modules[1]["fresh"] is False
    assert modules[1]["low_side_power_w"]["value"] is None
    assert modules[1]["calculated_lv_vi_w"]["value"] is None
    assert "live" not in str(modules[1]["freshness"])
