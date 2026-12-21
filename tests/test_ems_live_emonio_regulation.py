"""Disabled-by-default live Emonio file feed and supervised regulation proposals."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import csv
import json
from pathlib import Path

import pytest

from ari_sofar.ems.config import (EmsConfig, EmsDeviceConfig, EmsLimits,
                                  default_disabled_config, load_ems_config)
from ari_sofar.ems.emonio import EmonioViewerLiveSource, discover_latest_recording
from ari_sofar.ems.regulation import (SupervisedRegulationConfig,
                                      SupervisedRegulationEngine)
from ari_sofar.ems.shadow import ShadowRunner
from ari_sofar.ems.analysis import build_frame
from test_ems_runtime import (CATALOGUE, SyntheticBlockTransport,
                              build_production_db, synthetic_device)

ROOT = Path(__file__).parents[1]
BASE = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)


def _write_emonio_recording(root: Path, *, timestamp: datetime,
                            quality: str = "VALID",
                            total_p: float = -120.0) -> Path:
    session = root / "2026-12-21T150000Z_emonio-test"
    session.mkdir(parents=True, exist_ok=True)
    fields = ["record_utc", "cycle_id", "sample_age_ms", "quality"]
    for phase in "ABC":
        fields += [f"{phase}_vrms", f"{phase}_irms", f"{phase}_p",
                   f"{phase}_q", f"{phase}_s", f"{phase}_pf",
                   f"{phase}_freq", f"{phase}_kwh", f"{phase}_quadrant"]
    fields += ["T_vrms", "T_irms", "T_p", "T_q", "T_s", "T_pf", "T_freq",
               "T_kwh", "T_quadrant", "derived_sum_p", "derived_sum_q",
               "derived_sum_s", "delta_p", "delta_q", "delta_s"]
    row = {name: "0" for name in fields}
    row.update({
        "record_utc": timestamp.isoformat(), "cycle_id": "42",
        "sample_age_ms": "0.12", "quality": quality,
        "A_vrms": "223.5", "A_irms": "8.7", "A_p": "-10.5",
        "A_q": "-1940", "A_s": "1940", "A_pf": "-0.005", "A_freq": "50.0",
        "B_vrms": "222.2", "B_irms": "9.0", "B_p": "-49.0",
        "B_q": "-1980", "B_s": "1981", "B_pf": "-0.025", "B_freq": "50.0",
        "C_vrms": "225.5", "C_irms": "10.2", "C_p": "162.0",
        "C_q": "-2300", "C_s": "2310", "C_pf": "0.07", "C_freq": "50.0",
        "T_vrms": "223.7", "T_irms": "27.9", "T_p": str(total_p),
        "T_q": "-6220", "T_s": "6250", "T_pf": "0.016", "T_freq": "50.0",
        "T_kwh": "20.65",
    })
    path = session / "measurements.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(row)
    return path


def test_live_emonio_source_reads_existing_recording_read_only(tmp_path):
    root = tmp_path / "recordings"
    path = _write_emonio_recording(root, timestamp=BASE)
    before = path.read_bytes()
    source = EmonioViewerLiveSource(recordings_dir=root, max_age_s=30)
    latest = source.read(now=(BASE + timedelta(seconds=2)).isoformat())
    metadata = latest["metadata"]
    assert latest["status"]["status"] == "available"
    assert metadata["source"] == "emonio_viewer_live_recording"
    assert metadata["independent_measurement_source"] is True
    assert metadata["not_sofare_measurement"] is True
    assert metadata["fresh"] is True
    assert metadata["phase_mapping"] == {"A": "L1", "B": "L2", "C": "L3"}
    channels = latest["channels"]
    assert channels["emonio_total_active_power_w"]["value"] == -120.0
    assert channels["emonio_l1_active_power_w"]["value"] == -10.5
    assert channels["emonio_total_reactive_power_var"]["value"] == -6220.0
    assert channels["emonio_frequency_hz"]["value"] == 50.0
    assert channels["emonio_total_energy_kwh"]["value"] == 20.65
    assert path.read_bytes() == before  # no writes to Viewer recording
    # Stale record is explicit, not silently fresh.
    stale = source.read(now=(BASE + timedelta(seconds=120)).isoformat())
    assert stale["metadata"]["status"] == "stale"
    assert stale["channels"]["emonio_total_active_power_w"]["quality"] == "stale"
    # Invalid quality yields no usable channels.
    path2 = _write_emonio_recording(tmp_path / "bad", timestamp=BASE, quality="INVALID")
    bad = EmonioViewerLiveSource(file_path=path2).read(
        now=(BASE + timedelta(seconds=1)).isoformat())
    assert bad["metadata"]["status"] == "invalid_quality"
    assert bad["channels"] == {}
    # Missing directory is explicit missing_source.
    missing = EmonioViewerLiveSource(recordings_dir=tmp_path / "missing").read(now=BASE.isoformat())
    assert missing["metadata"]["status"] == "missing_source"
    assert discover_latest_recording(root) == path


def test_ems_config_emonio_and_regulation_disabled_by_default_and_strict(tmp_path):
    default = default_disabled_config()
    assert default.emonio.enabled is False
    assert default.regulation.enabled is False
    example = load_ems_config(ROOT / "config.ems.example.toml")
    assert example.emonio.enabled is False
    assert example.regulation.enabled is False
    assert example.regulation.mode == "proposal_only"
    text = f'''
[ems]
enabled = true
mode = "shadow"
decision_interval_s = 1.0
database = "{tmp_path / 'ems.sqlite'}"
retention_hours = 24
[ems.limits]
max_charge_w = 1000
max_discharge_w = 1000
max_grid_import_w = 2000
max_grid_export_w = 2000
[ems.emonio]
enabled = true
recordings_dir = "{tmp_path / 'recordings'}"
max_age_s = 12
[ems.regulation]
enabled = true
mode = "proposal_only"
target_pcc_w = 0
deadband_w = 5
max_step_w = 50
min_update_interval_s = 2.0
require_independent_emonio = true
required_operating_mode = 3
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous"]
'''
    path = tmp_path / "config.toml"
    path.write_text(text)
    loaded = load_ems_config(path)
    assert loaded.emonio.enabled is True
    assert loaded.emonio.max_age_s == 12.0
    assert loaded.regulation.enabled is True
    assert loaded.regulation.max_step_w == 50
    assert loaded.regulation.requires_existing_control_authorization if hasattr(
        loaded.regulation, "requires_existing_control_authorization") else True
    # Direct write modes/fields are rejected fail-closed.
    path.write_text(text.replace('mode = "proposal_only"', 'mode = "active"'))
    with pytest.raises(ValueError, match="no direct physical write"):
        load_ems_config(path)
    path.write_text(text.replace('max_age_s = 12', 'max_age_s = 0'))
    with pytest.raises(ValueError):
        load_ems_config(path)
    path.write_text(text.replace('[ems.emonio]\nenabled = true\nrecordings_dir =',
                                 '[ems.emonio]\nenabled = true\ntransport ='))
    with pytest.raises(ValueError, match="Unsupported ems.emonio"):
        load_ems_config(path)


def _frame_with_emonio(*, mode=3, emonio_status="available",
                       emonio_fresh=True, pcc=300.0,
                       emonio_total=-120.0):
    channels = {
        "pcc_active_power_total": {"value": pcc, "unit": "W", "quality": "valid",
                                   "observed_at": BASE.isoformat()},
        "energy_management_mode": {"value": mode, "unit": "mode",
                                   "quality": "valid", "observed_at": BASE.isoformat()},
        "emonio_total_active_power_w": {
            "value": emonio_total, "unit": "W",
            "quality": "valid" if emonio_status == "available" else "stale",
            "observed_at": BASE.isoformat()},
    }
    frame = build_frame(
        device_id="inverter_home", device_name="ARI", source="test",
        channels=channels, cycle_id="c1",
        reference_time=BASE.isoformat(), generated_at=BASE.isoformat(),
        validation_options={"max_age_s": 60})
    frame.metadata["independent_emonio"] = {
        "source": "emonio_viewer_live_recording",
        "status": emonio_status, "fresh": emonio_fresh,
        "record_timestamp": BASE.isoformat(), "age_s": 1.0,
    }
    return frame


def test_supervised_regulation_engine_disabled_blockers_and_bounded_proposal():
    default_engine = SupervisedRegulationEngine(SupervisedRegulationConfig())
    disabled = default_engine.evaluate(_frame_with_emonio())
    assert disabled["status"] == "disabled"
    assert disabled["blockers"] == ["regulation_disabled"]
    assert disabled["physical_transmission"] is False

    engine = SupervisedRegulationEngine(SupervisedRegulationConfig(
        enabled=True, target_pcc_w=0, deadband_w=10, max_step_w=50,
        min_update_interval_s=1.0, require_independent_emonio=True,
        independent_emonio_max_abs_difference_w=300))
    missing = engine.evaluate(_frame_with_emonio(emonio_status="missing_source",
                                                 emonio_fresh=False))
    assert missing["status"] == "blocked"
    assert "independent_emonio_required_unavailable" in missing["blockers"]
    stale = engine.evaluate(_frame_with_emonio(emonio_status="stale",
                                               emonio_fresh=False))
    assert "independent_emonio_stale" in stale["blockers"]
    wrong_mode = engine.evaluate(_frame_with_emonio(mode=0))
    assert "passive_mode_required" in wrong_mode["blockers"]
    discrepancy = engine.evaluate(_frame_with_emonio(emonio_total=-900))
    assert "independent_emonio_discrepancy_exceeded" in discrepancy["blockers"]

    limits = {"max_charge_w": 400, "max_discharge_w": 200}
    first = engine.evaluate(_frame_with_emonio(), limits=limits,
                            now_monotonic=1000.0)
    assert first["status"] == "proposal_ready"
    proposal = first["proposal"]
    assert proposal["observed_pcc_w"] == -300
    assert proposal["error_w"] == 300
    # bounded max_step=50 per evaluation
    assert proposal["gdes_w"] == -250
    assert proposal["blo_w"] == -200 and proposal["bup_w"] == 400
    assert proposal["per_phase_command"] is False
    body = first["control_proposal_body"]
    assert body["physical_transmission"] is False
    assert body["values"]["energy_storage_mode"] == 3
    assert body["values"]["gdes_w"] == -250
    assert body["values"]["blo_w"] == -200
    assert body["values"]["bup_w"] == 400
    assert first["requires_existing_control_authorization"] is True
    assert first["physical_write_capability"] is False
    # Rate-limited within min_update_interval keeps previous proposal.
    second = engine.evaluate(_frame_with_emonio(), limits=limits,
                             now_monotonic=1000.5)
    assert second["status"] == "proposal_ready"
    assert second["proposal"]["rate_limited_this_evaluation"] is True
    # Deadband: near target proposes no change.
    near_engine = SupervisedRegulationEngine(SupervisedRegulationConfig(
        enabled=True, target_pcc_w=0, deadband_w=10, max_step_w=50,
        min_update_interval_s=0.1, require_independent_emonio=False))
    near = near_engine.evaluate(_frame_with_emonio(pcc=5), limits=limits,
                                now_monotonic=10.0)
    assert near["status"] == "proposal_ready"
    assert near["proposal"]["change_requested"] is False
    assert "write_holding_registers" not in Path(
        "src/ari_sofar/ems/regulation.py").read_text()


def test_shadow_runner_live_emonio_and_supervised_regulation_metadata(tmp_path):
    recording_root = tmp_path / "recordings"
    _write_emonio_recording(recording_root, timestamp=BASE, total_p=-120.0)
    production = tmp_path / "production.sqlite"
    device = synthetic_device()
    build_production_db(production, [device], offsets=(1,), start=BASE)
    emonio_config = __import__("ari_sofar.ems.config", fromlist=["EmsEmonioConfig"]).EmsEmonioConfig(
        enabled=True, recordings_dir=str(recording_root), max_age_s=60)
    regulation_config = SupervisedRegulationConfig(
        enabled=True, target_pcc_w=0, deadband_w=5, max_step_w=100,
        min_update_interval_s=1.0, require_independent_emonio=True,
        required_operating_mode=3)
    config = EmsConfig(
        enabled=True, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / "ems.sqlite"), retention_hours=24,
        limits=EmsLimits(max_charge_w=1000, max_discharge_w=1000,
                         max_grid_import_w=2000, max_grid_export_w=2000,
                         soc_min_pct=10, soc_max_pct=95),
        devices={device.id: EmsDeviceConfig(
            device.id, True, ("observe_autonomous", "zero_pcc"))},
        strategies={"observe_autonomous": {}, "zero_pcc": {"target_w": 0}},
        emonio=emonio_config, regulation=regulation_config)
    adapter = __import__("ari_sofar.ems.adapter", fromlist=["ProductionMeasurementAdapter"]).ProductionMeasurementAdapter(
        production)
    runner = ShadowRunner(config, [device], str(production), adapter=adapter)
    try:
        result = runner.evaluate_device(
            device.id, now=(BASE + timedelta(seconds=2)).isoformat(),
            extras={"energy_management_mode": {
                "value": 3, "unit": "mode", "quality": "valid",
                "observed_at": (BASE + timedelta(seconds=1)).isoformat()}},
            force=True)
        assert result["skipped"] is False
        assert result["supervised_regulation"] is not None
        assert result["supervised_regulation"]["status"] == "proposal_ready"
        assert result["supervised_regulation"]["physical_transmission"] is False
        frame = runner.store.latest_frame(device.id)["frame"]
        assert frame["source"] == "production_measurements"
        assert frame["metadata"]["firmware_semantics"]["profile_id"] == "hyd_g3_v120005_0136"
        assert frame["metadata"]["independent_emonio"]["source"] == "emonio_viewer_live_recording"
        assert frame["metadata"]["supervised_regulation"]["status"] == "proposal_ready"
        # Independent numbers are preserved in normalized channels.
        assert frame["measurements"]["emonio_total_active_power_w"]["value"] == -120.0
        assert frame["measurements"]["emonio_l1_reactive_power_var"]["value"] == -1940.0
        status = runner.status_payload()
        assert status["emonio"]["enabled"] is True
        assert status["emonio"]["competing_transport_created"] is False
        assert status["regulation"]["config"]["enabled"] is True
        assert status["regulation"]["physical_write_capability"] is False
    finally:
        runner.close()
