#!/usr/bin/env python3
"""Focused deterministic tests for the Self-use P1/P2/headroom/LOAD model.

Pure standard-library unittest; no device, database or network access.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simulate_ds_passive as m  # noqa: E402


class TestP1P2Equations(unittest.TestCase):
    def test_v120_signed_p2_vs_v112_abs_p2(self):
        p1 = (25.0, -75.0, -10.0)
        p2 = (30.0, -20.0, 40.0)
        r120 = m.p1_p2_phase_model('v120', p1, p2)
        r112 = m.p1_p2_phase_model('v112', p1, p2)
        self.assertEqual(r120['p2_phases_effective'], [30.0, -20.0, 40.0])
        self.assertEqual(r112['p2_phases_effective'], [30.0, 20.0, 40.0])
        self.assertEqual(r120['corrected_phases'], [-5.0, -55.0, -50.0])
        self.assertEqual(r112['corrected_phases'], [-5.0, -95.0, -50.0])
        self.assertAlmostEqual(r120['corrected_total'], -110.0)
        self.assertAlmostEqual(r112['corrected_total'], -150.0)
        # Distinct aggregates preserved: signed sum vs abs(sum) vs sum(abs).
        self.assertAlmostEqual(r112['p1_sum_signed'], -60.0)
        self.assertAlmostEqual(r112['p1_abs_sum'], 60.0)
        self.assertAlmostEqual(r112['p1_sum_abs_phases'], 110.0)
        self.assertAlmostEqual(r112['p2_sum_abs_phases'], 90.0)
        self.assertAlmostEqual(r112['p2_sum_signed'], 50.0)

    def test_positive_p2_identical_between_variants(self):
        r120 = m.p1_p2_phase_model('v120', (25, -75, -10), (30, 20, 40))
        r112 = m.p1_p2_phase_model('v112', (25, -75, -10), (30, 20, 40))
        self.assertEqual(r120['corrected_phases'], r112['corrected_phases'])
        self.assertEqual(r120['corrected_total'], r112['corrected_total'])


class TestResidualAndHeadroom(unittest.TestCase):
    def test_residual_floor_exact_sign_and_zero(self):
        self.assertEqual(m.residual_floor_10(0.0), -10.0)
        self.assertEqual(m.residual_floor_10(5.0), 10.0)
        self.assertEqual(m.residual_floor_10(-5.0), -10.0)
        self.assertEqual(m.residual_floor_10(10.0), 10.0)
        self.assertEqual(m.residual_floor_10(-10.0), -10.0)
        self.assertEqual(m.residual_floor_10(25.0), 25.0)

    def test_headroom_signed_vs_abs_total(self):
        p1 = (25.06024096385542, -74.97991967871486, -9.518072289156626)
        r120 = m.headroom_model('v120', p1, 400.0, residuals=p1)
        r112 = m.headroom_model('v112', p1, 400.0, residuals=p1)
        self.assertAlmostEqual(r120['p1_total_used_w'], sum(p1))
        self.assertAlmostEqual(r112['p1_total_used_w'], abs(sum(p1)))
        self.assertAlmostEqual(r120['headroom_w'] - r112['headroom_w'], 39.62516733601071, places=6)
        self.assertTrue(r120['max_abs_nonbinding'])
        self.assertTrue(r120['spread_nonbinding'])
        self.assertTrue(r112['max_abs_nonbinding'])
        self.assertTrue(r112['spread_nonbinding'])

    def test_headroom_uses_filtered_signed_total_v120_and_min_10w(self):
        p1 = (0.0, 0.0, 0.0)
        r120 = m.headroom_model('v120', p1, 100.0, p1_filtered_signed_total=-50.0)
        self.assertAlmostEqual(r120['headroom_w'], 50.0)
        r_floor = m.headroom_model('v112', p1, 0.0)
        self.assertEqual(r_floor['headroom_w'], 10.0)
        r_floor120 = m.headroom_model('v120', p1, 0.0)
        self.assertEqual(r_floor120['headroom_w'], 10.0)

    def test_headroom_does_not_use_sum_abs_p1(self):
        p1 = (25.0, -75.0, -10.0)
        a = m.headroom_model('v112', p1, 400.0)
        b = m.headroom_model('v112', (p1[0], p1[1], p1[2]), 400.0)
        self.assertEqual(a['p1_sum_abs_phases_w'], 110.0)
        self.assertEqual(a['headroom_w'], b['headroom_w'])
        self.assertNotEqual(a['headroom_w'], max((400.0 - 110.0) / 3.0, 10.0))

    def test_phase_c_nonbinding_ceiling_thresholds(self):
        p1 = (25.06024096385542, -74.97991967871486, -9.518072289156626)
        h120 = m.headroom_model('v120', p1, 400.0, residuals=p1)
        h112 = m.headroom_model('v112', p1, 400.0, residuals=p1)
        threshold = 3.0 * max(h120['max_abs_floored_residual_w'],
                              h120['spread_floored_residual_w'])
        self.assertAlmostEqual(threshold + sum(p1), 240.68273092369478, places=6)
        self.assertAlmostEqual(threshold + abs(sum(p1)), 359.55823293172693, places=6)
        self.assertFalse(m.headroom_model('v112', p1, 200.0, residuals=p1)['spread_nonbinding'])
        self.assertTrue(m.headroom_model('v112', p1, 400.0, residuals=p1)['spread_nonbinding'])


class TestLoadEpsReporting(unittest.TestCase):
    def test_three_near_40w_phases_report_30w_each_total_90w(self):
        for variant in ('v112', 'v120'):
            r = m.load_eps_registers(variant, (39.4, 39.7, 39.9))
            self.assertEqual(r['raw_words'], [3, 3, 3])
            self.assertEqual(r['phase_reported_w'], [30, 30, 30])
            self.assertEqual(r['total_raw_word'], 9)
            self.assertEqual(r['total_reported_w'], 90)

    def test_v120_clamps_negative_p2_v112_abs_reports_positive(self):
        r120 = m.load_eps_registers('v120', (-35.0, 10.0, 20.0))
        r112 = m.load_eps_registers('v112', (-35.0, 10.0, 20.0))
        self.assertEqual(r120['raw_words'], [0, 1, 2])
        self.assertEqual(r120['total_reported_w'], 30)
        self.assertEqual(r112['raw_words'], [3, 1, 2])
        self.assertEqual(r112['total_reported_w'], 60)

    def test_total_is_sum_of_truncated_phase_words(self):
        r = m.load_eps_registers('v112', (39.9, 39.9, 39.9))
        self.assertEqual(r['total_raw_word'], sum(r['raw_words']))
        self.assertEqual(r['total_reported_w'], 10 * sum(r['raw_words']))

    def test_v112_factor_helper_floor_and_truncation(self):
        self.assertEqual(m.load_eps_phase_word('v112', 39.9, factor=0.0), 3)
        self.assertEqual(m.load_eps_phase_word('v112', 39.9, factor=1.0), 3)
        self.assertEqual(m.load_eps_phase_word('v112', 20.0, factor=2.0), 4)
        self.assertEqual(m.load_eps_phase_word('v120', 39.9), 3)
        self.assertEqual(m.load_eps_phase_word('v120', 40.0), 4)
        self.assertEqual(m.load_eps_phase_word('v120', 95.0), 9)
        self.assertEqual(m.load_eps_phase_word('v120', 99.9), 9)


class TestSelfUseMode0AndSharedDS(unittest.TestCase):
    def test_v112_symmetric_and_v120_default_schedule(self):
        for variant in ('v112', 'v120'):
            r = m.selfuse_mode0_schedule(variant, 400.0)
            self.assertEqual((r['Gdes'], r['Bup'], r['Blo']), (0.0, 400.0, -400.0))
            self.assertFalse(r['conditional_v120_branch'])

    def test_v120_conditional_feedback_bound(self):
        r = m.selfuse_mode0_schedule('v120', 400.0, config_nibble=3,
                                     status_half=0, inv_total_raw=6,
                                     pcc_total_raw=2, ext_gen_raw=0,
                                     threshold_raw=0)
        self.assertTrue(r['conditional_v120_branch'])
        self.assertEqual(r['Bup'], 400.0)
        self.assertEqual(r['Blo'], -4.0)
        r0 = m.selfuse_mode0_schedule('v120', 400.0, config_nibble=3,
                                      status_half=0, inv_total_raw=0,
                                      pcc_total_raw=2)
        self.assertEqual(r0['Blo'], 0.0)
        rcap = m.selfuse_mode0_schedule('v120', 400.0, config_nibble=3,
                                        status_half=0, inv_total_raw=700)
        self.assertEqual(rcap['Blo'], -400.0)
        rthr = m.selfuse_mode0_schedule('v120', 400.0, config_nibble=3,
                                        status_half=0, inv_total_raw=6,
                                        threshold_raw=5)
        self.assertEqual(rthr['Blo'], -1.0)
        rfalse = m.selfuse_mode0_schedule('v120', 400.0, config_nibble=2,
                                          inv_total_raw=6, threshold_raw=99)
        self.assertFalse(rfalse['conditional_v120_branch'])
        self.assertEqual(rfalse['Blo'], -400.0)

    def test_selfuse_mode0_reuses_ds_law_and_differs_from_passive_floor(self):
        for variant in ('v120', 'v112'):
            self_s = m.steady(variant, 0, -400, 400, m.RegInput(x=0, y=0), passes=2000)
            pas_s = m.steady(variant, 0, 50, 400, m.RegInput(x=0, y=0), passes=2000)
            self.assertAlmostEqual(self_s.final_arg, 0.0, places=9)
            self.assertAlmostEqual(pas_s.final_arg, -50.0, places=9)
        # Identical synthetic feedback still exposes variant-specific internal states.
        s120 = m.steady('v120', 0, -400, 400, m.RegInput(x=-60, y=-220), passes=2000)
        s112 = m.steady('v112', 0, -400, 400, m.RegInput(x=-60, y=-220), passes=2000)
        self.assertAlmostEqual(s120.final_arg, 380.0, places=6)
        self.assertAlmostEqual(s112.final_arg, 320.0, places=6)


if __name__ == '__main__':
    unittest.main(verbosity=2)
