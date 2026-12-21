"""Disabled-by-default independent supervised regulation proposals."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.analysis import build_frame
from ari_sofar.ems.config import (EmsConfig, EmsDeviceConfig, EmsLimits,
                                  default_disabled_config, load_ems_config)
from ari_sofar.ems.regulation import (SupervisedRegulationConfig,
                                      SupervisedRegulationEngine)
from ari_sofar.ems.shadow import ShadowRunner
from test_ems_runtime import (SyntheticBlockTransport, build_production_db,
                              synthetic_device)

ROOT = Path(__file__).parents[1]
BASE = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)


def test_ems_config_regulation_disabled_by_default_and_strict(tmp_path):
    default = default_disabled_config()
    assert not hasattr(default, "emonio")
    assert default.regulation.enabled is False
    example = load_ems_config(ROOT / "config.ems.example.toml")
    assert not hasattr(example, "emonio")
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
[ems.regulation]
enabled = true
mode = "proposal_only"
target_pcc_w = 0
deadband_w = 5
max_step_w = 50
min_update_interval_s = 2.0
required_operating_mode = 3
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous"]
'''
    path = tmp_path / "config.toml"
    path.write_text(text)
    loaded = load_ems_config(path)
    assert loaded.regulation.enabled is True
    assert loaded.regulation.max_step_w == 50
    assert not hasattr(loaded, "emonio")
    # Direct write modes/fields are rejected fail-closed.
    path.write_text(text.replace('mode = "proposal_only"', 'mode = "active"'))
    with pytest.raises(ValueError, match="no direct physical write"):
        load_ems_config(path)
    path.write_text(text.replace(
        'required_operating_mode = 3',
        'required_operating_mode = 3\nrequire_independent_emonio = true'))
    with pytest.raises(ValueError, match="Unsupported ems.regulation"):
        load_ems_config(path)
    path.write_text(text + '\n[ems.emonio]\nenabled = true\n')
    with pytest.raises(ValueError, match="Unsupported ems field"):
        load_ems_config(path)


def _frame(*, mode=3, pcc=300.0):
    channels = {
        "pcc_active_power_total": {"value": pcc, "unit": "W",
                                   "quality": "valid",
                                   "observed_at": BASE.isoformat()},
        "energy_management_mode": {"value": mode, "unit": "mode",
                                   "quality": "valid",
                                   "observed_at": BASE.isoformat()},
    }
    return build_frame(
        device_id="inverter_home", device_name="ARI", source="test",
        channels=channels, cycle_id="c1",
        reference_time=BASE.isoformat(), generated_at=BASE.isoformat(),
        validation_options={"max_age_s": 60})


def test_supervised_regulation_engine_disabled_blockers_and_bounded_proposal():
    default_engine = SupervisedRegulationEngine(SupervisedRegulationConfig())
    disabled = default_engine.evaluate(_frame())
    assert disabled["status"] == "disabled"
    assert disabled["blockers"] == ["regulation_disabled"]
    assert disabled["physical_transmission"] is False

    limits = {"max_charge_w": 400, "max_discharge_w": 200}
    engine = SupervisedRegulationEngine(SupervisedRegulationConfig(
        enabled=True, target_pcc_w=0, deadband_w=10, max_step_w=50,
        min_update_interval_s=1.0))
    wrong_mode = engine.evaluate(_frame(mode=0), limits=limits,
                                 now_monotonic=10.0)
    assert "passive_mode_required" in wrong_mode["blockers"]
    missing_pcc = engine.evaluate(_frame(pcc=None), limits=limits,
                                  now_monotonic=11.0)
    assert "pcc_measurement_unavailable" in missing_pcc["blockers"]
    missing_bounds = engine.evaluate(_frame(), limits={"max_charge_w": 0,
                                                       "max_discharge_w": 0},
                                     now_monotonic=12.0)
    assert "battery_bounds_unavailable" in missing_bounds["blockers"]
    for result in (wrong_mode, missing_pcc, missing_bounds, disabled):
        assert "emonio" not in repr(result).lower()

    first = engine.evaluate(_frame(), limits=limits, now_monotonic=1000.0)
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
    assert "independent_emonio" not in first
    # Rate-limited within min_update_interval keeps previous proposal.
    second = engine.evaluate(_frame(), limits=limits, now_monotonic=1000.5)
    assert second["status"] == "proposal_ready"
    assert second["proposal"]["rate_limited_this_evaluation"] is True
    # Deadband: near target proposes no change.
    near_engine = SupervisedRegulationEngine(SupervisedRegulationConfig(
        enabled=True, target_pcc_w=0, deadband_w=10, max_step_w=50,
        min_update_interval_s=0.1))
    near = near_engine.evaluate(_frame(pcc=5), limits=limits,
                                now_monotonic=1010.0)
    assert near["status"] == "proposal_ready"
    assert near["proposal"]["change_requested"] is False
    assert "write_holding_registers" not in Path(
        "src/ari_sofar/ems/regulation.py").read_text()
    assert "emonio" not in Path(
        "src/ari_sofar/ems/regulation.py").read_text().lower()


def test_shadow_runner_regulation_metadata_without_external_measurement_source(
        tmp_path):
    production = tmp_path / "production.sqlite"
    device = synthetic_device()
    build_production_db(production, [device], offsets=(1,), start=BASE)
    regulation_config = SupervisedRegulationConfig(
        enabled=True, target_pcc_w=0, deadband_w=5, max_step_w=100,
        min_update_interval_s=1.0, required_operating_mode=3)
    config = EmsConfig(
        enabled=True, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / "ems.sqlite"), retention_hours=24,
        limits=EmsLimits(max_charge_w=1000, max_discharge_w=1000,
                         max_grid_import_w=2000, max_grid_export_w=2000,
                         soc_min_pct=10, soc_max_pct=95),
        devices={device.id: EmsDeviceConfig(
            device.id, True, ("observe_autonomous", "zero_pcc"))},
        strategies={"observe_autonomous": {}, "zero_pcc": {"target_w": 0}},
        regulation=regulation_config)
    adapter = ProductionMeasurementAdapter(production)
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
        assert "independent_emonio" not in frame["metadata"]
        assert frame["metadata"]["supervised_regulation"]["status"] == "proposal_ready"
        assert not any(name.startswith("emonio_") for name in frame["measurements"])
        status = runner.status_payload()
        assert "emonio" not in status
        assert status["regulation"]["config"]["enabled"] is True
        assert status["regulation"]["physical_write_capability"] is False
    finally:
        runner.close()
