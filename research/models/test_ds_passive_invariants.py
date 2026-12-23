#!/usr/bin/env python3
"""Focused invariant tests for the verified DS Passive model (research only).

Standard-library unittest; no device, gateway, database or network access.
Run directly or via research/verify_research.sh.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simulate_ds_passive as m  # noqa: E402


class TestResetAndHandler(unittest.TestCase):
    def test_reset_bounds_22000_and_handler_clamp_88000(self):
        s = m.State()
        self.assertEqual((s.u, s.l), (22000.0, -22000.0))
        m.handler_v120(s, 90000, -90000, 123, flag=1)
        self.assertEqual((s.t_up, s.t_lo), (88000.0, -88000.0))
        self.assertEqual(s.gdes, 123.0)
        # Handler bit3 target is 3DF@38, not helper gate 3C2@38.
        self.assertNotEqual(s.status3df38 & 0x8, 0)
        self.assertEqual(s.flag38, 0)

    def test_v120_flag0_f15a_asymmetry_preserved(self):
        s = m.State(prev16=10.0, prev1c=200.0)
        m.handler_v120(s, 300, 50, 77, flag=0, f15a_nonzero=True)
        self.assertEqual(s.gdes, 0.0)
        self.assertEqual((s.t_up, s.t_lo), (50.0, 200.0))
        s2 = m.State(prev16=10.0, prev1c=200.0)
        m.handler_v120(s2, 300, 50, 77, flag=0, f15a_nonzero=False)
        self.assertEqual((s2.t_up, s2.t_lo), (10.0, 200.0))


class TestHelperBounds(unittest.TestCase):
    @staticmethod
    def settle_helper(state, flags, inp=0.0, passes=200):
        for _ in range(passes):
            out = m.helper_bounds(state, inp, 'v120', m.RegInput(), flags)
        return out

    def test_default_steady_uses_u_l_and_ignores_flag38(self):
        for flags in ({}, {'flag38': 0}, {'flag38': 1}, {'flag38': 1, 'flag3e9': 1}):
            s = m.State(u=400.0, l=50.0)
            out = self.settle_helper(s, flags, inp=0.0)
            self.assertAlmostEqual(out, 50.0, places=6)
            self.assertAlmostEqual(s.b_up, 400.0, places=6)
            self.assertAlmostEqual(s.b_lo, 50.0, places=6)

    def test_else_scale_branch_uses_actual_3e6_08(self):
        s = m.State(u=400.0, l=0.5, scale_3e=25.0, flag38=1)
        # L <= 0.9, flag38!=0, flag3e9==0 -> sources +/-scale_3e.
        flags = {'flag38': 1, 'scale': 999.0}
        out = self.settle_helper(s, flags, inp=100.0)
        self.assertAlmostEqual(s.b_up, 25.0, places=6)
        self.assertAlmostEqual(s.b_lo, -25.0, places=6)
        self.assertAlmostEqual(out, 25.0, places=6)

    def test_bit9_forces_pm22000(self):
        s = m.State(u=400.0, l=50.0)
        out = self.settle_helper(s, {'bit3c5_9': 1}, inp=10.0)
        self.assertAlmostEqual(out, 22000.0, places=6)
        self.assertAlmostEqual(s.b_up, 22000.0, places=6)
        self.assertAlmostEqual(s.b_lo, 22000.0, places=6)

    def test_f26_forces_zero(self):
        s = m.State(u=400.0, l=50.0, f26=1)
        out = self.settle_helper(s, {}, inp=10.0)
        self.assertAlmostEqual(out, 0.0, places=6)
        self.assertAlmostEqual(s.b_up, 0.0, places=6)
        self.assertAlmostEqual(s.b_lo, 0.0, places=6)

    def test_array_path_bit7_population_and_sum(self):
        s = m.State(u=400.0, l=50.0, f146=[10.0, 12.5, 20.0, 7.5])
        out = self.settle_helper(s, {'bit3c5_7': 1}, inp=0.0)
        self.assertAlmostEqual(out, 50.0, places=6)
        self.assertAlmostEqual(s.b_up, 22000.0, places=6)
        self.assertEqual(s.f14e, [50.0, 50.0, 50.0, 50.0])

    def test_array_path_f15e_exact_gating(self):
        base = [12.5, 25.0, 30.0, 40.0]
        # F15E[0]=1 only: r0 adds F146[0]; r1 (even pair) adds F14E[1]=L;
        # r2/r3 are skipped because F15E[2/3]=0 and r&0xFFFE != 0.
        s = m.State(u=400.0, l=50.0, f146=list(base))
        out = self.settle_helper(s, {'f15e': [1, 0, 0, 0]}, inp=0.0)
        self.assertAlmostEqual(out, 12.5 + 50.0, places=6)
        # F15E[0]&[1]: r0/r1 both add F146, r2/r3 skipped; independent of Blo.
        for blo in (50.0, 100.0):
            s = m.State(u=400.0, l=blo, f146=list(base))
            out = self.settle_helper(s, {'f15e': [1, 1, 0, 0]}, inp=0.0)
            self.assertAlmostEqual(out, 12.5 + 25.0, places=6)
        # All F15E entries: all four F146 summed, cap 22000.
        s = m.State(u=400.0, l=50.0, f146=list(base))
        out = self.settle_helper(s, {'f15e': [1, 1, 1, 1]}, inp=0.0)
        self.assertAlmostEqual(out, 107.5, places=6)
        # F15E[2] alone does NOT select the array path (only [0]/[1] tested
        # at 0x8AF9B..0x8AFA0); default U/L is used.
        s = m.State(u=400.0, l=50.0, f146=list(base))
        out = self.settle_helper(s, {'f15e': [0, 0, 1, 0]}, inp=0.0)
        self.assertAlmostEqual(out, 50.0, places=6)
        self.assertEqual(s.f14e, [0.0, 0.0, 0.0, 0.0])

    def test_array_f14e_update_only_r01_when_l_le_09(self):
        s = m.State(l=0.5, f146=[10.0, 20.0, 30.0, 40.0],
                    f14e=[1.0, 2.0, 3.0, 4.0])
        out = m.helper_bounds(s, 25.0, 'v120', m.RegInput(),
                              {'bit7': 0, 'bit3c5_7': 1})
        # r0 = max(25 - F146[1],0)=5; r1=max(25-F146[0],0)=15; r2/r3 hold.
        self.assertEqual(s.f14e, [5.0, 15.0, 3.0, 4.0])
        # bit7=1 sums all F146; first call ramps 0.7 toward sum 100.
        self.assertAlmostEqual(s.b_lo, 70.0, places=6)
        self.assertAlmostEqual(s.b_up, 0.7 * 22000.0, places=6)
        self.assertAlmostEqual(out, max(25.0, s.b_lo), places=6)

    def test_array_total_capped_22000(self):
        s = m.State(l=50.0, f146=[10000.0, 10000.0, 10000.0, 10000.0])
        out = self.settle_helper(s, {'bit3c5_7': 1}, inp=0.0)
        self.assertAlmostEqual(out, 22000.0, places=6)

    def test_f146_population_floor(self):
        self.assertEqual(m.populate_f146(2.0, [10.0, -5.0, 0.0, 3.0]),
                         [20.0, 0.001, 0.001, 6.0])

    def test_channel_state_f146_individual_and_f15e_matrix(self):
        # F146 individual contributions and floor from EF00*3C5@04.
        r = m.f146_individual_contributions(2.0, [10.0, -5.0, 0.0, 3.0])
        self.assertEqual(r['f146'], [20.0, 0.001, 0.001, 6.0])
        self.assertEqual(r['total'], 26.002)
        self.assertEqual(r['floor_indices'], [1, 2])
        # Exact F15E/bit7/F14E per-slot contributions.
        f146 = [12.5, 7.5, 5.0, 2.5]
        a = m.array_path_contributions(f146, [1, 0, 0, 0], 0, 50.0, 0.0)
        self.assertTrue(a['path_selected'])
        self.assertEqual(a['contributions_by_index'], [12.5, 50.0, 0.0, 0.0])
        self.assertEqual(a['sources'], ['F146', 'F14E', 'skipped', 'skipped'])
        b = m.array_path_contributions(f146, [1, 1, 0, 0], 0, 50.0, 0.0)
        self.assertEqual(b['total_lower'], 20.0)
        c = m.array_path_contributions(f146, [0, 0, 1, 0], 0, 50.0, 0.0)
        self.assertFalse(c['path_selected'])
        d = m.array_path_contributions(f146, [1, 0, 1, 0], 0, 0.5, 20.0,
                                       [9.0, 9.0, 9.0, 9.0])
        # F14E[0]=max(20-7.5,0)=12.5; F14E[1]=max(20-12.5,0)=7.5; r2 F146 added.
        self.assertEqual(d['updated_f14e'], [12.5, 7.5, 9.0, 9.0])
        self.assertEqual(d['contributions_by_index'], [12.5, 7.5, 5.0, 0.0])
        # bit7=1 sums all four F146 regardless F15E; cap applies in helper.
        e = m.array_path_contributions(f146, [0, 0, 0, 0], 1, 50.0, 0.0)
        self.assertEqual(e['total_lower'], 27.5)
        self.assertEqual(e['sources'], ['F146'] * 4)

    def test_channel_state_alternative_path_vs_default_and_ef00_scaling(self):
        # Synthetic candidate switch: bit7 array path gives Blo-independent
        # ~10 W, default U/L gives Blo tracking. Not a runtime-state claim.
        for variant in ('v120', 'v112'):
            s = m.State(f146=[2.5] * 4)
            h = m.handler_v120 if variant == 'v120' else m.handler_v112
            step = m.reg_v120 if variant == 'v120' else m.reg_v112
            h(s, 400, 50, 0)
            for _ in range(1200):
                step(s, m.RegInput(), {'bit3c5_7': 1})
            self.assertAlmostEqual(s.final_arg, -10.0, places=6)
            h(s, 400, 100, 0)
            for _ in range(1200):
                step(s, m.RegInput(), {'bit3c5_7': 1})
            self.assertAlmostEqual(s.final_arg, -10.0, places=6)
            h(s, 400, 100, 0)
            for _ in range(1200):
                step(s, m.RegInput(), {})
            self.assertAlmostEqual(s.final_arg, -100.0, places=6)
            h(s, 400, 50, 0)
            for _ in range(1200):
                step(s, m.RegInput(), {})
            self.assertAlmostEqual(s.final_arg, -50.0, places=6)
        # EF00 scaling input changes F146 linearly; reciprocal reference uses
        # max(EF00,1) denominator.
        self.assertEqual(m.f146_individual_contributions(0.5, [20.0, 4.0])['f146'],
                         [10.0, 2.0, 0.001, 0.001])
        self.assertAlmostEqual(m.reciprocal_channel_reference(100.0, 0.5, 0.0), 50.0)
        self.assertAlmostEqual(m.reciprocal_channel_reference(100.0, 0.5, 5.0), 10.0)


class TestFactorUpdate(unittest.TestCase):
    def test_bypass_gate_forces_factor_one(self):
        for flags in ({'flag38': 0}, {'bit3c5_7': 1}, {'bit3c5_9': 1},
                      {'flag38': 1, 'flag3e9': 1}):
            s = m.State(factor=0.25)
            if 'flag38' in flags:
                s.flag38 = flags['flag38']
            if 'flag3e9' in flags:
                s.flag3e9 = flags['flag3e9']
            out = m.factor_update(s, -50.0, m.RegInput(b=10, x=0, y=0), flags, 'v120')
            self.assertEqual(out, -50.0)
            self.assertEqual(s.factor, 1.0)

    def test_replacement_only_b_le_abs_yx_and_l_le_09(self):
        inp = m.RegInput(b=120.0, x=-50.0, y=-40.0)  # |y-x| = 10, b>|y-x|
        s = m.State(flag38=1, l=0.5, factor=1.0)
        out = m.factor_update(s, -50.0, inp, {}, 'v120')
        # b > |y-x| so no replacement; factor increments since x<=-100? x=-50,
        # b<300,l<0.9,-100<x<-0.01 -> decrements 0.002.
        self.assertAlmostEqual(s.factor, 0.998)
        self.assertAlmostEqual(out, 0.998 * -50.0)
        inp2 = m.RegInput(b=120.0, x=-50.0, y=80.0)  # |y-x|=130 >= b
        s2 = m.State(flag38=1, l=0.5, factor=1.0)
        out2 = m.factor_update(s2, -50.0, inp2, {}, 'v120')
        # Replacement -> -min(120,100)=-100; factor decrements to .998.
        self.assertAlmostEqual(s2.factor, 0.998)
        self.assertAlmostEqual(out2, 0.998 * -100.0)
        s3 = m.State(flag38=1, l=0.9, factor=0.5)
        out3 = m.factor_update(s3, -50.0, inp2, {}, 'v120')
        # Exact boundary: replacement gate is L<=0.9 (still replaces), while
        # increment gate is L>=0.9 (increments factor).
        self.assertAlmostEqual(s3.factor, 0.502)
        self.assertAlmostEqual(out3, 0.502 * -100.0)

    def test_factor_clamps_0_1(self):
        inp = m.RegInput(b=300.0, x=0.0, y=0.0)
        s = m.State(flag38=1, l=0.5, factor=1.0)
        m.factor_update(s, -50.0, inp, {}, 'v120')
        self.assertEqual(s.factor, 1.0)
        s2 = m.State(flag38=1, l=0.5, factor=0.0)
        inp_dec = m.RegInput(b=10.0, x=-50.0, y=-50.0)
        m.factor_update(s2, -50.0, inp_dec, {}, 'v120')
        self.assertEqual(s2.factor, 0.0)


class TestRegulationAndScheduleIndependence(unittest.TestCase):
    def test_default_steady_blo50_100(self):
        for variant in ('v120', 'v112'):
            for blo, expected in ((50.0, -50.0), (100.0, -100.0)):
                s = m.steady(variant, 0, blo, 400, m.RegInput(en=1, count=1))
                self.assertAlmostEqual(s.helper_out, blo, places=6)
                self.assertAlmostEqual(s.final_arg, expected, places=6)
                self.assertAlmostEqual(s.factor, 1.0, places=6)

    def test_array_path_schedule_independence(self):
        for variant in ('v120', 'v112'):
            step = m.reg_v120 if variant == 'v120' else m.reg_v112
            h = m.handler_v120 if variant == 'v120' else m.handler_v112
            outs = []
            for blo in (50.0, 100.0):
                s = m.State(f146=[12.5, 0.001, 0.001, 0.001])
                h(s, 400, blo, 0, flag=1)
                for _ in range(1500):
                    step(s, m.RegInput(en=1, count=1), {'bit3c5_7': 1})
                outs.append(s.final_arg)
            self.assertAlmostEqual(outs[0], -12.503, places=6)
            self.assertAlmostEqual(outs[0], outs[1], places=9)

    def test_v112_residual(self):
        s = m.steady('v112', 0, 50, 400, m.RegInput(en=1, count=1))
        self.assertAlmostEqual(s.final_arg, -50.0, places=6)
        self.assertAlmostEqual(s.packet26, -53.25, places=6)


class TestAllocatorAndChannels(unittest.TestCase):
    def test_allocator_limits_offset_zero(self):
        for variant in ('v120', 'v112'):
            for final_arg, expected in ((-50.0, -50.0), (-12.5, -12.5),
                                        (-100.0, -100.0)):
                s = m.State()
                if variant == 'v120':
                    flags = {'b3b9_1e': 0.0, 'b3b7_2c': 10.0}
                else:
                    flags = {'3b9_1e': 0.0, '3b7_24': 10.0}
                r = m.allocator_limits(s, variant, final_arg, flags)
                self.assertAlmostEqual(r['charge_limit'], expected, places=6)
                self.assertAlmostEqual(r['discharge_limit'], 440.0, places=6)
                self.assertEqual(r['offset'], 0.0)

    def test_allocator_special_branch(self):
        for variant, flags in (
            ('v120', {'b3b7_1e': 1}),
            ('v120', {'3df36_b5': 1}),
            ('v120', {'3df33': 1}),
            ('v112', {'b3b7_1e': 1}),
            ('v112', {'3de34': 1}),
        ):
            s = m.State(offset_3c2_3a=123.0)
            r = m.allocator_limits(s, variant, -50.0, flags)
            self.assertEqual(r['offset'], 0.0)
            self.assertEqual(r['charge_limit'], -22000.0)
            self.assertEqual(r['discharge_limit'], 22000.0)

    def test_allocator_offset_update_and_direction(self):
        s = m.State()
        r = m.allocator_limits(s, 'v120', -50.0,
                               {'b3b9_1e': 10.0, 'b3b7_2c': 0.0})
        self.assertAlmostEqual(r['offset'], 5.0)
        self.assertAlmostEqual(r['charge_limit'], -55.0)
        s.offset_3c2_3a = 100.0
        r2 = m.allocator_limits(s, 'v120', 25.0,
                                {'b3b9_1e': -100.0, 'b3b7_2c': 0.0})
        self.assertAlmostEqual(r2['offset'], 95.0)
        self.assertAlmostEqual(r2['charge_limit'], -535.0)
        self.assertAlmostEqual(r2['discharge_limit'], 25.0)

    def test_channel_selection_counterfactual(self):
        c4 = m.channel_allocation_counterfactual(50.0, [4, 4, 4, 4])
        self.assertEqual(c4['active_channel_indices'], [0, 1, 2, 3])
        self.assertAlmostEqual(c4['structural_delivered_estimate'], 50.0)
        c1 = m.channel_allocation_counterfactual(50.0, [4, 0, 0, 0])
        self.assertEqual(c1['active_channel_indices'], [0])
        self.assertAlmostEqual(c1['structural_delivered_estimate'], 12.5)
        c0 = m.channel_allocation_counterfactual(50.0, [0, 0, 0, 0])
        self.assertAlmostEqual(c0['structural_delivered_estimate'], 0.0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
