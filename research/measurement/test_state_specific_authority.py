#!/usr/bin/env python3
"""Pure-synthetic tests for state-specific authority correction (Task A)."""
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_state_specific_authority as m  # noqa: E402


class TestStateSpecificHelpers(unittest.TestCase):
    def test_fit_and_unknown_never_zero(self):
        f = m.fit_xy([0, 1, 2, 3], [1, 3, 5, 7])
        self.assertAlmostEqual(f['slope'], 2.0)
        self.assertAlmostEqual(f['intercept'], 1.0)
        self.assertEqual(f['slope_ci95'], [2.0, 2.0])
        c = m.matrix_cell(None, 'unknown_unmeasured_in_this_state')
        self.assertIsNone(c['value'])
        self.assertIn('unknown', c['status'])

    def test_firmware_counterfactuals_show_gdes_lift_and_bup_cap(self):
        fw = m.firmware_counterfactuals()
        for variant in ('v120', 'v112'):
            rows = {r['gdes_w']: r for r in fw['gdes_with_blo_lower_bound_50_bup_400'][variant]}
            self.assertEqual(rows[-100]['zero_feedback_helper_w'], 50.0)
            self.assertTrue(rows[-100]['zero_feedback_lower_bound_pinned'])
            self.assertGreater(rows[100]['zero_feedback_helper_w'], 50.0)
            self.assertTrue(rows[200]['zero_feedback_upper_bound_pinned'])
            # Synthetic feedback shifts threshold but preserves directional behavior.
            self.assertEqual(rows[-100]['synthetic_feedback_helper_w'], 50.0)
            self.assertGreater(rows[0]['synthetic_feedback_helper_w'], 50.0)
            pin = fw['blo_equals_bup_pin'][variant]
            self.assertEqual({r['helper_w'] for r in pin if r['blo_w'] == 100}, {100.0})
            bv = fw['bup_variation_gdes_300_blo_350'][variant]
            self.assertTrue(any(r['upper_bound_pinned'] for r in bv))

    def test_symbolic_and_experiment_are_explicit(self):
        sym = m.symbolic_firmware_assessment()
        self.assertTrue(sym['gdes_under_active_battery_lower_bound']['answer'].startswith('YES'))
        self.assertIn('Bup binding', sym['bup_binding_effect']['answer'])
        self.assertIn('not established', sym['q_under_zero_pv']['could_provide_independent_control_authority'].lower())
        exp = m.minimal_experiment()
        self.assertIn('not authorized/performed', exp['status'])
        self.assertIn('independent', exp['preconditions'][1].lower())

    def test_matrix_svg_valid(self):
        states = {}
        for key in ('selfuse', 'passive_pre_trigger_zero_pv',
                    'passive_post_trigger_zero_pv', 'passive_pv_supported'):
            states[key] = {'inputs': {}}
            for inp in ('gdes_w', 'blo_w', 'bup_w', 'q_raw'):
                if inp == 'blo_w' and key == 'passive_post_trigger_zero_pv':
                    cell = {o: m.matrix_cell(1.0, 'measured_local_triggered_branch', [0.9, 1.1])
                            for o in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')}
                elif inp == 'gdes_w' and key == 'selfuse':
                    cell = {o: m.matrix_cell(None, 'not_applicable_inactive_schedule')
                            for o in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')}
                else:
                    cell = {o: m.matrix_cell(None, 'unknown_unmeasured_in_this_state')
                            for o in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')}
                states[key]['inputs'][inp] = cell
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'm.svg'
            m.make_matrix_svg(states, p)
            ET.parse(p)
            txt = p.read_text()
            self.assertIn('unknown', txt)
            self.assertIn('unmeasured in this state', txt)


if __name__ == '__main__':
    unittest.main()
