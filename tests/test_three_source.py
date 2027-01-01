import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from ari_sofar.chint.catalogue import load_meter_catalogue
from ari_sofar.cli import main
from ari_sofar.three_source import (compare_three_sources, load_chint_export,
                                    load_emonio_export, load_sofar_pcc_export)

ROOT = Path(__file__).parents[1]
BASE = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.isoformat()


def _write_emonio(path):
    phases = ("A", "B", "C", "T")
    fields = ["record_utc", "cycle_id", "sample_age_ms", "quality"]
    for phase in phases:
        fields.extend([f"{phase}_vrms", f"{phase}_irms", f"{phase}_p",
                       f"{phase}_q", f"{phase}_s", f"{phase}_pf",
                       f"{phase}_freq", f"{phase}_kwh", f"{phase}_quadrant"])
    rows = []
    for index in range(3):
        at = BASE + timedelta(seconds=5 * index)
        row = {
            "record_utc": _iso(at), "cycle_id": str(100 + index),
            "sample_age_ms": "0.1", "quality": "VALID",
        }
        p_values = {"A": 1000.0 + 10 * index, "B": -100.0,
                    "C": -300.0, "T": 600.0 + 10 * index}
        for phase in phases:
            p = p_values[phase]
            q = -100.0 if phase != "T" else -300.0
            row.update({
                f"{phase}_vrms": 230.0 + index * 0.1,
                f"{phase}_irms": 5.0 if phase == "A" else 1.0,
                f"{phase}_p": p,
                f"{phase}_q": q,
                f"{phase}_s": (p * p + q * q) ** 0.5,
                f"{phase}_pf": p / max((p * p + q * q) ** 0.5, 1.0),
                f"{phase}_freq": 50.0,
                f"{phase}_kwh": 10.0 + index,
                f"{phase}_quadrant": "Q3",
            })
        rows.append(row)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _chint_rows(offset_s=0.2, include_offset=True):
    ats = [BASE + timedelta(seconds=5 * i + (offset_s if include_offset else 0.0))
           for i in range(3)]
    registers = {
        "grid_voltage_ua": ("a", 230.0),
        "grid_voltage_ub": ("b", 229.8),
        "grid_voltage_uc": ("c", 230.2),
        "grid_current_ia": ("a", 5.0),
        "grid_current_ib": ("b", 1.0),
        "grid_current_ic": ("c", 2.0),
        "grid_active_power_a": ("a", 1000.0),
        "grid_active_power_b": ("b", -100.0),
        "grid_active_power_c": ("c", -300.0),
        "grid_active_power_total": ("total", 600.0),
        "grid_reactive_power_a": ("a", -100.0),
        "grid_reactive_power_b": ("b", -100.0),
        "grid_reactive_power_c": ("c", -100.0),
        "grid_reactive_power_total": ("total", -300.0),
        "grid_power_factor_a": ("a", 0.995),
        "grid_power_factor_b": ("b", -0.707),
        "grid_power_factor_c": ("c", -0.949),
        "grid_power_factor_total": ("total", 0.894),
        "grid_frequency": ("total", 50.0),
    }
    rows = []
    for index, at in enumerate(ats):
        for register_id, (_, base_value) in registers.items():
            value = base_value + (index * 1.0 if register_id == "grid_active_power_a" else 0.0)
            rows.append({
                "register_id": register_id,
                "observed_at": _iso(at),
                "value_secondary": value,
                "value_primary": value * 40.0,
                "raw_words_json": json.dumps([1, 2]),
                "unit": "unit",
                "sign_status": "signed_direction_not_mapped_to_import_export",
                "semantic_status": "provisional_research",
                "primary_status": "candidate_from_observed_ratios_unvalidated",
                "ratio_status": "observed",
                "ratio_ir_at": 40.0,
                "ratio_ur_at": 1.0,
                "meter_id": "chint_home",
                "source_label": "synthetic_fixture",
            })
    return rows, registers, ats


def _write_chint(path, *, offset_s=0.2, include_offset=True):
    rows, registers, ats = _chint_rows(offset_s=offset_s, include_offset=include_offset)
    fields = ["register_id", "observed_at", "value_secondary", "value_primary",
              "raw_words_json", "unit", "sign_status", "semantic_status",
              "primary_status", "ratio_status", "ratio_ir_at", "ratio_ur_at",
              "meter_id", "source_label"]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return registers, ats


def _write_sofar(path, *, offset_s=0.1):
    ats = [BASE + timedelta(seconds=5 * i + offset_s) for i in range(3)]
    fields = ["device_id", "cycle_id", "measurement_id", "name",
              "response_timestamp", "communication_outcome",
              "decoding_outcome", "storage_outcome", "value", "unit",
              "original_register_words", "register_address", "sign_status",
              "semantic_status"]
    values = [
        ("pcc_active_power_l1", 1005.0 + 10.0, "W", 1160),
        ("pcc_active_power_l2", 100.0, "W", 1176),  # opposite sign vs CHINT/Emonio
        ("pcc_active_power_l3", -295.0, "W", 1192),
        ("pcc_active_power_total", 810.0, "W", 1160 + 8),
        ("pcc_current_l1", 5.1, "A", 1170),
        ("pcc_current_l2", 1.1, "A", 1182),
        ("pcc_current_l3", 2.05, "A", 1194),
        ("pcc_reactive_power_l1", -95.0, "var", 1160 + 0x0B),
        ("pcc_reactive_power_l2", -95.0, "var", 1160 + 0x16),
        ("pcc_reactive_power_l3", -95.0, "var", 1160 + 0x21),
        ("pcc_reactive_power_total", -285.0, "var", 1160 + 0x09),
        ("pcc_power_factor_l1", 0.99, "1", 1160 + 0x0C),
        ("pcc_power_factor_l2", -0.7, "1", 1160 + 0x17),
        ("pcc_power_factor_l3", -0.94, "1", 1160 + 0x22),
        ("power_factor_total_reported", 0.88, "1", 1213),
        ("pcc_apparent_power_total_reported", 0.0, "VA", 1162),
        ("ac_frequency", 50.0, "Hz", 1120),
    ]
    rows = []
    for index, at in enumerate(ats):
        for name, base_value, unit, address in values:
            rows.append({
                "device_id": "inverter_home",
                "cycle_id": f"cycle-{index}",
                "measurement_id": str(index * 100 + len(rows)),
                "name": name,
                "response_timestamp": _iso(at),
                "communication_outcome": "success",
                "decoding_outcome": "success",
                "storage_outcome": "success",
                "value": base_value,
                "unit": unit,
                "original_register_words": json.dumps([int(base_value) & 0xFFFF]),
                "register_address": address,
                "sign_status": "unvalidated_preserved",
                "semantic_status": "provisional",
            })
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def synthetic_exports(tmp_path):
    emonio = tmp_path / "emonio.csv"
    chint = tmp_path / "chint.csv"
    sofar = tmp_path / "sofar.csv"
    _write_emonio(emonio)
    _write_chint(chint)
    _write_sofar(sofar)
    return {"emonio": emonio, "chint": chint, "sofar": sofar}


def test_three_source_statistics_alignment_plots_and_provenance(tmp_path, synthetic_exports):
    analysis = tmp_path / "analysis"
    output = tmp_path / "comparison.json"
    report = compare_three_sources(
        emonio_export=synthetic_exports["emonio"],
        chint_export=synthetic_exports["chint"],
        sofar_export=synthetic_exports["sofar"],
        start=BASE, end=BASE + timedelta(seconds=12), anchor="emonio",
        tolerance_s=1.0, output_json=output, analysis_dir=analysis)

    assert report["contract"] == "three_source_electrical_comparison_v1"
    assert report["read_only_offline"] is True
    assert report["alignment"]["simultaneous"] is False
    assert report["alignment"]["interpolation"] is False
    assert report["phase_mapping"]["status"].startswith("assumed_identity")
    assert report["phase_mapping"]["verified_physical_wiring"] is False
    assert report["clock_offsets_s"] == {"emonio": 0.0, "chint": 0.0, "sofar": 0.0}
    assert report["sources"]["chint"]["ct_pt_provenance"]["primary_status_counts"][
        "candidate_from_observed_ratios_unvalidated"] > 0
    assert report["sources"]["chint"]["ratio_status_counts"]["observed"] > 0
    assert report["sources"]["chint"]["synthetic"] is True
    assert report["sources"]["sofar"]["sign_status_counts"]["unvalidated_preserved"] > 0
    assert report["sources"]["emonio"]["quality_counts"]["VALID"] == 3
    # Secondary CHINT values (not the 40x primary candidates) are used.
    chint_stats = report["independent_statistics"]["chint"]["active_power:L1"]
    assert chint_stats["mean"] == pytest.approx(1001.0)
    assert chint_stats["max"] < 2000
    emonio_stats = report["independent_statistics"]["emonio"]["active_power:L1"]
    assert emonio_stats["mean"] == pytest.approx(1010.0)
    sofar_stats = report["independent_statistics"]["sofar"]["active_power:L2"]
    assert sofar_stats["mean"] == pytest.approx(100.0)

    comparisons = {(item["quantity"], item["phase"]): item
                   for item in report["comparisons"]}
    l2 = comparisons[("active_power", "L2")]
    assert l2["anchor_samples"] == 3
    assert l2["sources"]["chint"]["aligned_present"] == 3
    assert l2["sources"]["sofar"]["aligned_present"] == 3
    assert l2["pairwise"]["chint_minus_sofar"]["sign_disagreements"] == 3
    assert l2["pairwise"]["chint_minus_sofar"]["difference_stats"]["mean"] == pytest.approx(-200.0)
    assert l2["pairwise"]["emonio_minus_chint"]["difference_stats"]["mean"] == pytest.approx(0.0)
    pair = l2["sample_pairs"][0]
    assert pair["sources"]["chint"]["raw_words"] == [1, 2]
    assert pair["sources"]["sofar"]["raw_words"] is not None
    assert pair["sources"]["chint"]["native_phase"] == "b"
    assert pair["sources"]["chint"]["provenance"]["ratio_ir_at"] == 40.0
    assert pair["sources"]["chint"]["provenance"]["ratio_ur_at"] == 1.0
    assert pair["sources"]["chint"]["provenance"]["primary_status"] == \
        "candidate_from_observed_ratios_unvalidated"

    assert json.loads(output.read_text())["contract"] == report["contract"]
    for name in ("source_statistics.csv", "aligned_differences.csv",
                 "aligned_samples.csv", "active_power_time_series.svg",
                 "reactive_power_time_series.svg", "voltage_time_series.svg"):
        assert (analysis / name).is_file(), name
    svg = (analysis / "active_power_time_series.svg").read_text()
    ET.fromstring(svg)
    assert "discrete observations, no interpolation" in svg
    assert "emonio" in svg and "chint" in svg and "sofar" in svg
    assert "L1" in svg and "L2" in svg and "L3" in svg and "total" in svg
    rows = list(csv.DictReader((analysis / "aligned_differences.csv").open()))
    assert any(row["quantity"] == "active_power" and row["phase"] == "L2" and
               row["pair"] == "chint_minus_sofar" for row in rows)


def test_clock_offsets_phase_mapping_and_missing_coverage(tmp_path, synthetic_exports):
    report = compare_three_sources(
        emonio_export=synthetic_exports["emonio"],
        chint_export=synthetic_exports["chint"],
        sofar_export=synthetic_exports["sofar"],
        start=BASE, end=BASE + timedelta(seconds=12),
        tolerance_s=0.05,
        clock_offsets_s={"chint": -0.2, "sofar": -0.1},
        phase_map={"a": "L2", "b": "L1", "c": "L3", "total": "total"},
    )
    assert report["clock_offsets_s"] == {"emonio": 0.0, "chint": -0.2, "sofar": -0.1}
    assert report["phase_mapping"]["status"] == \
        "operator_supplied_phase_mapping_unverified"
    comparisons = {(item["quantity"], item["phase"]): item
                   for item in report["comparisons"]}
    # The native CHINT phase-a voltage now appears under L2 with zero time offset.
    voltage_l2 = comparisons[("voltage", "L2")]
    assert voltage_l2["sources"]["chint"]["aligned_present"] == 3
    assert voltage_l2["sources"]["chint"]["matched_offset_s"]["max"] == pytest.approx(0.0)
    assert voltage_l2["sample_pairs"][0]["sources"]["chint"]["native_phase"] == "a"
    assert voltage_l2["sample_pairs"][0]["sources"]["chint"]["phase"] == "L2"
    active_l1 = comparisons[("active_power", "L1")]
    assert active_l1["sources"]["chint"]["aligned_present"] == 3
    assert active_l1["sample_pairs"][0]["sources"]["chint"]["native_phase"] == "b"

    # Empty CHINT export yields explicit missingness, never interpolated values.
    empty = tmp_path / "empty_chint.csv"
    empty.write_text("register_id,observed_at,value_secondary\n", encoding="utf-8")
    missing = compare_three_sources(
        emonio_export=synthetic_exports["emonio"], chint_export=empty,
        sofar_export=synthetic_exports["sofar"],
        start=BASE, end=BASE + timedelta(seconds=12), tolerance_s=1.0)
    comparisons = {(item["quantity"], item["phase"]): item
                   for item in missing["comparisons"]}
    l1 = comparisons[("active_power", "L1")]
    assert l1["sources"]["chint"]["aligned_present"] == 0
    assert l1["sources"]["chint"]["aligned_missing"] == 3
    assert l1["pairwise"]["emonio_minus_chint"]["paired_count"] == 0
    assert missing["sources"]["chint"]["samples_loaded"] == 0


def test_chint_sqlite_export_loader_reads_secondary_with_ratio_provenance(chint_demo):
    samples, meta = load_chint_export(
        chint_demo.meter_db, meter_id=chint_demo.home.meter_id)
    assert meta["kind"] == "meter_sqlite_read_only"
    assert meta["samples_loaded"] > 0
    assert meta["synthetic"] is True
    assert "not used" in meta["ct_pt_provenance"]["comparison_uses"]
    assert any(sample["raw_words"] is not None for sample in samples)
    voltage = next(sample for sample in samples
                   if sample["quantity"] == "voltage" and sample["phase"] == "L1")
    assert voltage["provenance"]["value_layer"] == "secondary_side"
    assert voltage["aligned_at"] == voltage["observed_at"]


def test_cli_compare_three_source(tmp_path, synthetic_exports, capsys):
    output = tmp_path / "cli-report.json"
    analysis = tmp_path / "cli-analysis"
    assert main([
        "--config", str(ROOT / "config.example.toml"),
        "meters", "compare-three-source",
        "--emonio-export", str(synthetic_exports["emonio"]),
        "--chint-export", str(synthetic_exports["chint"]),
        "--sofar-export", str(synthetic_exports["sofar"]),
        "--start", _iso(BASE),
        "--end", _iso(BASE + timedelta(seconds=12)),
        "--tolerance", "1.0",
        "--output", str(output),
        "--analysis-dir", str(analysis),
    ]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert output.is_file()
    assert printed["contract"] == "three_source_electrical_comparison_v1"
    assert (analysis / "active_power_time_series.svg").is_file()
