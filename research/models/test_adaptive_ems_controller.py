#!/usr/bin/env python3
"""Deterministic tests for the offline adaptive EMS research model."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adaptive_ems_controller as m  # noqa: E402


class TestObserverAndSafety(unittest.TestCase):
    def test_sign_and_state_classification(self):
        limits = m.Limits()
        obs = m.Observer(limits)
        cmd = m.CommandState(mode=3, gdes_w=0.0, blo_w=100.0, bup_w=400.0)
        meas = m.Measurement(
            timestamp_s=0.0, mode=3, gdes_w=0.0, blo_w=100.0, bup_w=400.0,
            battery_power_w=100.0, battery_voltage_v=400.0,
            battery_soc_pct=60.0, battery_temperature_c=23.0,
            pcc_raw_active_power_w=-150.0, pv_power_w=0.0)
        self.assertEqual(meas.grid_import_w, 150.0)
        obs.classify(meas, cmd)
        state, problems = obs.classify(
            m.Measurement(**{**meas.__dict__, "timestamp_s": 10.0}), cmd)
        self.assertEqual(state, "passive_tracking")
        self.assertEqual(problems, [])
        low = m.Measurement(**{**meas.__dict__, "battery_power_w": 15.0})
        # Fresh observer at t=0 then settled low-branch at t=25.
        obs2 = m.Observer(limits)
        obs2.classify(low, cmd)
        state, _ = obs2.classify(
            m.Measurement(**{**low.__dict__, "timestamp_s": 25.0}), cmd)
        self.assertEqual(state, "passive_low_branch")

    def test_stale_fault_and_bms_permission_override(self):
        limits = m.Limits()
        controller = m.AdaptiveEMSController(limits)
        base = m.Measurement(
            timestamp_s=10.0, mode=3, blo_w=50.0, bup_w=400.0,
            battery_power_w=50.0, battery_voltage_v=400.0,
            battery_soc_pct=50.0, battery_temperature_c=23.0,
            pcc_raw_active_power_w=-100.0, pv_power_w=0.0)
        stale = m.Measurement(**{**base.__dict__, "stale_s": 9.0})
        d = controller.step(stale)
        self.assertEqual(d.action, "HOLD_DEGRADED")
        self.assertEqual(d.reason, "telemetry_stale_or_communication_unavailable")
        fault = m.Measurement(**{**base.__dict__, "fault_active": True})
        d = controller.step(fault)
        self.assertEqual(d.action, "REQUEST_SAFE_FALLBACK")
        self.assertEqual(d.reason, "fault_active")
        # Latched until explicit operator reset; no further automatic writes.
        d2 = controller.step(base)
        self.assertEqual(d2.action, "LOCKOUT_HOLD")
        controller.reset_fault_latch(True)
        controller2 = m.AdaptiveEMSController(limits)
        denied = m.Measurement(**{**base.__dict__, "bms_charge_permission": False})
        d3 = controller2.step(denied)
        self.assertEqual(d3.action, "REQUEST_SAFE_FALLBACK")
        self.assertEqual(d3.reason, "bms_charge_permission_denied")

    def test_infeasible_positive_charge_is_explicit(self):
        controller = m.AdaptiveEMSController(m.Limits(import_budget_w=0.0))
        controller.observer.last_tracking_seen = True
        controller.command = m.CommandState(mode=3, blo_w=0.0, bup_w=400.0)
        meas = m.Measurement(
            timestamp_s=0.0, mode=3, gdes_w=0.0, blo_w=0.0, bup_w=400.0,
            battery_power_w=0.0, battery_voltage_v=400.0,
            battery_soc_pct=50.0, battery_temperature_c=23.0,
            pcc_raw_active_power_w=-50.0, pv_power_w=0.0)
        controller.observer.classify(meas, controller.command)
        controller.observer.valid_since_command_s = -100.0
        controller.observer.last_command_key = (3, 0.0, 0.0, 400)
        d = controller.step(meas)
        self.assertEqual(d.action, "HOLD")
        self.assertIn("no_charge_feasible_within_import_budget",
                      d.detail.get("policy_reason"))
        self.assertEqual(d.proposed_blo_w, None)


class TestScenariosAndPareto(unittest.TestCase):
    def test_deterministic_scenarios_and_budgets(self):
        first = m.run_scenarios()
        second = m.run_scenarios()
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))
        scenarios = {s["scenario"]: s for s in first["scenarios"]}
        ari = scenarios["ari_like_budget_180w"]
        self.assertLessEqual(ari["writes"], 4)
        self.assertGreater(ari["sustained_charge_w"], 60.0)
        self.assertLessEqual(ari["mean_import_w"], 180.0)
        self.assertEqual(ari["over_budget_cycles"], 0)
        self.assertEqual(ari["final_blo_w"], 100.0)
        labor = scenarios["labor_like_budget_60w"]
        self.assertGreater(labor["sustained_charge_w"], 0.0)
        self.assertLessEqual(labor["mean_import_w"], 60.0)
        self.assertEqual(labor["over_budget_cycles"], 0)
        self.assertEqual(labor["writes"], 2)
        infeasible = scenarios["ari_like_budget_0w_infeasible"]
        self.assertEqual(infeasible["writes"], 0)
        self.assertEqual(infeasible["sustained_charge_w"], 0.0)
        low = scenarios["ari_low_branch_activation_required"]
        self.assertEqual(low["writes"], 1)  # mode only, never a schedule probe
        self.assertEqual(low["final_blo_w"], 0.0)
        self.assertIn("state_dependent_authority_unconfirmed_no_repeated_probe",
                      low["reason_counts"])
        probe = scenarios["ari_low_branch_explicit_probe"]
        self.assertEqual(probe["action_counts"].get("COMMISSIONING_TRIGGER_PROBE"), 1)
        self.assertEqual(probe["final_state"], "passive_tracking")
        noisy = scenarios["ari_noisy_write_endurance"]
        self.assertLessEqual(noisy["writes"], 6)
        self.assertLessEqual(noisy["over_budget_cycles"], 1)
        fault = scenarios["ari_fault_fallback"]
        self.assertEqual(fault["final_mode"], 0)
        self.assertEqual(fault["action_counts"].get("REQUEST_SAFE_FALLBACK"), 1)
        comm = scenarios["ari_comm_loss_fallback"]
        self.assertEqual(comm["final_mode"], 0)
        self.assertEqual(comm["action_counts"].get("REQUEST_SAFE_FALLBACK"), 1)
        manual = scenarios["ari_manual_override"]
        self.assertGreater(manual["action_counts"].get("YIELD_MANUAL", 0), 0)

    def test_pareto_frontiers_and_shared_authority_limit(self):
        data = m.run_scenarios()
        ari = data["pareto"]["ari_triggered_zero_pv"]
        labor = data["pareto"]["labor_observed_50w"]
        self.assertEqual(ari[0]["blo_w"], 0.0)
        self.assertAlmostEqual(ari[10]["blo_w"], 100.0)
        self.assertAlmostEqual(ari[10]["grid_import_w"], 151.85, places=2)
        self.assertAlmostEqual(ari[10]["battery_charge_w"], 100.0, places=2)
        point50 = next(p for p in labor if p["blo_w"] == 50.0)
        self.assertAlmostEqual(point50["grid_import_w"], 0.0, places=3)
        self.assertAlmostEqual(point50["battery_charge_w"], 50.0, places=2)
        # Both profiles show coupled monotonic import vs Blo; no row can
        # increase battery charge while reducing grid import in the model.
        for points in (ari, labor):
            for a, b in zip(points, points[1:]):
                self.assertGreaterEqual(b["grid_import_w"], a["grid_import_w"])
                self.assertGreaterEqual(b["battery_charge_w"],
                                        a["battery_charge_w"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
