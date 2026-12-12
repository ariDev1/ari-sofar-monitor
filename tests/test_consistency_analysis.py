import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from ari_sofar.storage import Store

ROOT = Path(__file__).parents[1]


def load_module():
    spec = importlib.util.spec_from_file_location(
        "analyze_electrical_consistency",
        ROOT / "scripts/analyze_electrical_consistency.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_database(path, device="inverter_test"):
    store = Store(path)
    db = store.db
    mask = [0x0000, 0x0000, 0xFFFF, 0xFFFF]
    cycles = [
        ("cycle-1", "2026-12-12T12:00:00+00:00", 60.0, 10.0, 20.0),
        ("cycle-2", "2026-12-12T12:00:06+00:00", 60.0, 10.0, 20.0),
        ("cycle-3", "2026-12-12T12:00:12+00:00", 80.0, 0.0, 20.0),
    ]
    for cycle_id, started_at, total, p1, p2 in cycles:
        db.execute(
            "INSERT INTO cycles(cycle_id, device_id, started_at, completed_at, "
            "catalogue_id, catalogue_version, decoder_version) "
            "VALUES (?, ?, ?, ?, 'cat', '1', '1')",
            (cycle_id, device, started_at, started_at))
        words = list(mask) + [0] * 58
        db.execute(
            "INSERT INTO blocks(cycle_id, device_id, name, start_address, "
            "register_count, request_started_at, response_received_at, outcome, "
            "raw_words_json) VALUES (?, ?, 'ac', 0x0480, 62, ?, ?, 'success', ?)",
            (cycle_id, device, started_at, started_at, json.dumps(words)))
        db.execute(
            "INSERT INTO blocks(cycle_id, device_id, name, start_address, "
            "register_count, request_started_at, response_received_at, outcome) "
            "VALUES (?, ?, 'pv', 0x0580, 50, ?, ?, 'success')",
            (cycle_id, device, started_at, started_at))
        db.execute(
            "INSERT INTO blocks(cycle_id, device_id, name, start_address, "
            "register_count, request_started_at, response_received_at, outcome) "
            "VALUES (?, ?, 'battery', 0x0600, 50, ?, ?, 'success')",
            (cycle_id, device, started_at, started_at))
        values = {
            "inverter_active_power_total": total,
            "inverter_active_power_l1": p1,
            "inverter_active_power_l2": p2,
            "inverter_active_power_l3": 0.0,
            "pcc_active_power_total": 0.0,
            "pcc_active_power_l1": 0.0,
            "pcc_active_power_l2": 0.0,
            "pcc_active_power_l3": 0.0,
            "ac_voltage_l1": 230.0,
            "ac_voltage_l2": 230.0,
            "ac_voltage_l3": 230.0,
            "inverter_current_l1": 1.0,
            "inverter_current_l2": 1.0,
            "inverter_current_l3": 1.0,
            "pcc_current_l1": 0.0,
            "pcc_current_l2": 0.0,
            "pcc_current_l3": 0.0,
            "inverter_reactive_power_total": 0.0,
            "inverter_apparent_power_total_reported": 0.0,
            "pcc_apparent_power_total_reported": 0.0,
            "pv1_power": 100.0,
            "pv2_power": 0.0,
            "battery1_power": 50.0,
        }
        for name, value in values.items():
            db.execute(
                "INSERT INTO measurements(cycle_id, device_id, name, raw_address, "
                "raw_words_json, value, unit, decoder_version, semantic_status, "
                "catalogue_version, request_started_at, response_received_at) "
                "VALUES (?, ?, ?, 0, '[]', ?, 'W', '1', 'measured', '1', ?, ?)",
                (cycle_id, device, name, value, started_at, started_at))
    db.commit()
    snapshot = db.execute("SELECT COUNT(*) FROM measurements").fetchone()[0]
    store.db.close()
    return snapshot


def table_fingerprint(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("cycles", "blocks", "measurements")
        } | {"dump": db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]}
    finally:
        db.close()


def test_analyze_uses_persisted_evidence_read_only(tmp_path):
    module = load_module()
    database = tmp_path / "history.sqlite"
    build_database(database)
    before = table_fingerprint(database)
    result = module.analyze(
        str(database), "inverter_test",
        "2026-12-12T12:00:00+00:00", "2026-12-12T13:00:00+00:00", 6.0)
    assert table_fingerprint(database) == before
    assert result["coverage"]["cycles"] == 3
    assert result["coverage"]["ac_blocks_analysed"] == 3
    assert result["coverage"]["failed_blocks"] == 0
    # Phase sum vs reported total: (10+20) - 60, (10+20) - 60, (0+20) - 80.
    assert result["phase_total_difference_reported"]["max"] == -30.0
    assert result["phase_total_difference_reported"]["min"] == -60.0
    # The synthetic mask declares bits 0..31, so L1 (base+15) and L2 (base+26)
    # are supported while L3 (base+37) is declared unsupported.
    assert result["phase_mask_status"] == {"supported": 6, "unsupported": 3}
    assert result["phase_power_sum_mask_supported"]["count"] == 0
    # Contradictory values are still reported as observations.
    assert result["phase_power_sum_reported"]["count"] == 3
    assert result["energy_integration"]["coverage_seconds"] > 0
    assert "never labelled a conversion loss" in result["residual_note"]


def test_reports_are_reproducible_for_the_same_interval(tmp_path):
    module = load_module()
    database = tmp_path / "history.sqlite"
    build_database(database)
    start, end = "2026-12-12T12:00:00+00:00", "2026-12-12T13:00:00+00:00"
    first = module.analyze(str(database), "inverter_test", start, end, 6.0)
    second = module.analyze(str(database), "inverter_test", start, end, 6.0)
    assert first == second


def test_quantization_report_preserves_observed_grid():
    module = load_module()
    report = module.quantization_report({0.0: 5, 10.0: 3, 20.0: 1})
    assert report["distinct_values"] == 3
    assert report["sample_count"] == 9
    assert report["observed_steps"] == [10.0]
    assert report["smallest_nonzero_step"] == 10.0


def test_open_read_only_rejects_writes(tmp_path):
    module = load_module()
    database = tmp_path / "history.sqlite"
    build_database(database)
    db = module.open_read_only(str(database))
    try:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM measurements")
    finally:
        db.close()
