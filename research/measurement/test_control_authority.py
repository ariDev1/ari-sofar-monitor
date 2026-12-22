#!/usr/bin/env python3
"""Deterministic pure-synthetic tests for analyze_control_authority.py.

No device, database, private evidence or network access.
"""
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_control_authority as m  # noqa: E402

UTC = timezone.utc


class TestSignsAndStates(unittest.TestCase):
    def test_snapshot_pcc_normalization_converts_to_raw_sign(self):
        # Snapshot metric is normalized import-positive; raw decoder sign is opposite.
        self.assertEqual(m.pcc_raw_from_snapshot_metric(100.0), -100.0)
        self.assertEqual(m.pcc_raw_from_snapshot_metric(-80.0), 80.0)
        self.assertIsNone(m.pcc_raw_from_snapshot_metric(None))

    def test_finalize_cycles_residual_and_pv_total(self):
        t = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        raw = {'c1': {'cycle_id': 'c1', 'time': t, 'device_id': m.DEVICE_ARI,
                      'vals': {'battery1_power': 50.0, 'inverter_active_power_total': -32.0,
                               'pv1_power': 0.0, 'pv2_power': 0.0,
                               'battery1_voltage': 400.0, 'battery1_current': 0.125},
                      'raw': {}}}
        out = m.finalize_cycles(raw, m.DEVICE_ARI)
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0]['vals']['pv_total'], 0.0)
        self.assertAlmostEqual(out[0]['vals']['residual_dc_power'], 18.0)
        self.assertAlmostEqual(out[0]['vals']['battery1_vi_power'], 50.0)

    def test_apply_readback_updates_only_named_fields(self):
        st = dict(m.DEFAULT_STATE)
        m.apply_readback(st, 'combined_passive_target',
                         {'gdes_w': -100, 'blo_w': 50, 'bup_w': 400})
        self.assertEqual(st['gdes_w'], -100.0)
        self.assertEqual(st['blo_w'], 50.0)
        self.assertEqual(st['bup_w'], 400.0)
        m.apply_readback(st, 'remote_power_block',
                         {'power_control_flags': 3,
                          'active_export_limit_raw': 1000,
                          'active_import_limit_raw': 500,
                          'reactive_power_setpoint_raw': -1000,
                          'power_factor_setpoint_raw': 100})
        self.assertEqual(st['active_import_limit_raw'], 500)
        self.assertEqual(st['reactive_power_setpoint_raw'], -1000)
        self.assertEqual(st['energy_storage_mode'], 0)


class TestStatisticsAndMatrix(unittest.TestCase):
    def test_ols_exact_line_and_ci(self):
        fit = m.ols([0, 1, 2, 3], [1, 3, 5, 7])
        self.assertAlmostEqual(fit['slope'], 2.0)
        self.assertAlmostEqual(fit['intercept'], 1.0)
        self.assertAlmostEqual(fit['r2'], 1.0)
        self.assertEqual(fit['slope_ci95'], [2.0, 2.0])

    def test_ols_noisy_ci_contains_zero_for_null_effect(self):
        fit = m.ols([-53, 10, 100, 400], [1.8, 10.0, 5.9, 4.5])
        self.assertLess(fit['slope_ci95'][0], 0.0)
        self.assertGreater(fit['slope_ci95'][1], 0.0)

    def test_singular_values_and_condition_number(self):
        sv = m.singular_values([[3.0, 0.0], [0.0, 4.0], [0.0, 0.0]])
        self.assertAlmostEqual(sv[0], 4.0)
        self.assertAlmostEqual(sv[1], 3.0)
        self.assertAlmostEqual(sv[0] / sv[1], 4.0 / 3.0)

    def test_summarize_window_guard_and_pv_classification(self):
        t0 = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        vals = {'battery1_power': 50.0, 'inverter_active_power_total': -32.0,
                'pcc_active_power_total': -104.0, 'pv1_power': 0.0, 'pv2_power': 0.0}
        cycles = []
        for i, dt in enumerate((0, 1, 6, 7, 8)):
            cycles.append({'cycle_id': f'c{i}', 'time': t0 + timedelta(seconds=dt),
                           'device_id': m.DEVICE_ARI, 'vals': dict(vals), 'raw': {}})
        win = m.summarize_window(cycles, t0, t0 + timedelta(seconds=8),
                                 guard_after=5.0, guard_before=1.0)
        self.assertEqual(win['cycles_n'], 2)  # t+6 and t+7 only (t+8 is excluded by guard_before)
        self.assertTrue(win['pv_zero_all'])
        self.assertEqual(win['reported_pv_classification'], 'zero_reported_pv')
        self.assertEqual(win['uncertainty_w']['battery_power_w'], 5.0)


class TestAuxiliaryAndReference(unittest.TestCase):
    def test_auxiliary_readback_verification_and_supersession(self):
        t = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        obs = [{'t': t + timedelta(seconds=5), 'pid': 'passive_setpoints',
                'schedule': (0, 50, 400)}]
        cmds = [
            {'session_id': 's', 'command_audit_id': '1', 'recorded_at': t,
             'command_type': 'combined_passive_target', 'physical_transmission': True,
             'applied': True, 'readback_match': True},
            {'session_id': 's', 'command_audit_id': '2', 'recorded_at': t + timedelta(seconds=2),
             'command_type': 'operating_mode_transition', 'physical_transmission': True,
             'applied': True, 'readback_match': True},
        ]
        states = {'1': {'gdes_w': 0.0, 'blo_w': 50.0, 'bup_w': 400.0,
                        'energy_storage_mode': 3},
                  '2': {'energy_storage_mode': 0}}
        res = m.verify_auxiliary_readbacks(obs, cmds, states)
        self.assertEqual(res['checks_total'], 2)
        # Schedule observation arrives after the next command superseded it;
        # mode transition has no energy_storage_mode observation, so both are unverified.
        self.assertEqual(res['verified_total'], 0)
        # Place schedule observation before next command -> verified.
        obs2 = [{'t': t + timedelta(seconds=1), 'pid': 'passive_setpoints',
                 'schedule': (0, 50, 400)}]
        res2 = m.verify_auxiliary_readbacks(obs2, cmds, states)
        self.assertEqual(res2['verified_total'], 1)


class TestPlotsAndClassification(unittest.TestCase):
    @staticmethod
    def synthetic_model():
        triggered = [
            {'blo_w': 50.0, 'battery_power_w': 50.0,
             'pcc_active_power_total_raw_w': -104.0,
             'uncertainty_battery_w': 5.0, 'uncertainty_pcc_raw_w': 5.0,
             'branch': 'triggered_charge'},
            {'blo_w': 320.0, 'battery_power_w': 320.0,
             'pcc_active_power_total_raw_w': -377.0,
             'uncertainty_battery_w': 5.0, 'uncertainty_pcc_raw_w': 5.0,
             'branch': 'triggered_charge'},
        ]
        low = [{'blo_w': 50.0, 'battery_power_w': 8.0,
                'pcc_active_power_total_raw_w': -54.0,
                'uncertainty_battery_w': 5.0, 'uncertainty_pcc_raw_w': 5.0,
                'branch': 'low_charge_pretrigger'}]
        fit = m.ols([50.0, 320.0], [-104.0, -377.0])
        return {
            'triggered_branch': {'points': triggered, 'fit_pcc_vs_battery': fit,
                                 'fit_inverter_vs_battery': {},
                                 'fit_battery_vs_blo': {}, 'blo_domain_w': [50.0, 320.0]},
            'low_charge_pretrigger_branch': {'points': low},
            'selfuse_zero_pv': [{'battery_power_w': -52.0,
                                 'pcc_active_power_total_raw_w': -0.3,
                                 'uncertainty_battery_w': 5.0,
                                 'uncertainty_pcc_raw_w': 5.0}],
            'pv_supported_not_zero_pv': [{'blo_w': 110.0, 'battery_power_w': 110.0,
                                          'pcc_active_power_total_raw_w': -0.2}],
            'labor_reference': {'battery_power_w': 77.7,
                                'pcc_active_power_total_raw_w': 0.6,
                                'uncertainty_battery_w': 10.0,
                                'uncertainty_pcc_raw_w': 10.0},
        }

    def test_reachable_and_matrix_plots_are_deterministic_and_valid_svg(self):
        model = self.synthetic_model()
        sensitivity = {
            'matrix': {
                'inputs': ['gdes_w', 'blo_w', 'bup_w', 'q_raw'],
                'outputs': ['battery_power_w', 'inverter_active_power_total_w',
                            'pcc_active_power_total_raw_w'],
                'cells': {
                    'gdes_w': {k: {'value': 0.0, 'status': 'measured_no_significant_local_effect',
                                   'slope_ci95': [-0.05, 0.05]} for k in
                               ('battery_power_w', 'inverter_active_power_total_w',
                                'pcc_active_power_total_raw_w')},
                    'blo_w': {k: {'value': v, 'status': 'supported_state_conditional',
                                  'slope_ci95': [v - 0.01, v + 0.01]} for k, v in
                              (('battery_power_w', 1.0),
                               ('inverter_active_power_total_w', -1.0),
                               ('pcc_active_power_total_raw_w', -1.0))},
                    'bup_w': {k: {'value': None, 'status': 'not_identified_nonbinding_tested_range'}
                              for k in ('battery_power_w', 'inverter_active_power_total_w',
                                        'pcc_active_power_total_raw_w')},
                    'q_raw': {k: {'value': None, 'status': 'not_supported_as_zero_pv_active_jacobian',
                                  'pv_supported_full_scale_deltas': {'-1000': -100.0, '1000': -150.0}}
                              for k in ('battery_power_w', 'inverter_active_power_total_w',
                                        'pcc_active_power_total_raw_w')},
                },
                'singular_values_gdes_blo_numeric': [1.7, 0.01],
                'condition_number_gdes_blo_numeric': 170.0,
                'point_estimate_rank_gdes_blo': 2,
                'gdes_95ci_includes_zero_all_outputs': True,
                'uncertainty_aware_robust_rank': 1,
            }
        }
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / 'reachable.svg'
            p2 = Path(td) / 'reachable2.svg'
            m.write_reachable_plot(model, [], p1)
            m.write_reachable_plot(model, [], p2)
            self.assertEqual(p1.read_text(), p2.read_text())
            ET.parse(p1)
            txt = p1.read_text()
            self.assertIn('Target: battery', txt)
            self.assertIn('Labor C', txt)
            pm = Path(td) / 'matrix.svg'
            m.write_matrix_plot(sensitivity, pm)
            ET.parse(pm)
            mt = pm.read_text()
            self.assertIn('uncertainty-aware robust active rank = 1', mt)
            self.assertIn('not identified', mt)

    def test_classification_c_requires_insufficient_authority(self):
        sensitivity = {'matrix': {'uncertainty_aware_robust_rank': 1}}
        reachable = {'target_region': {'zero_pv_ari_observation_count_inside': 0}}
        independent = {'contemporaneous_independent_meter_available': False}
        c = m.classify_result(sensitivity, reachable, independent)
        self.assertEqual(c['result'], 'C')
        self.assertIsNone(c['bounded_external_control_proposed'])
        self.assertIn('No supported/documented command provides independent', c['exact_limitation'])


if __name__ == '__main__':
    unittest.main()
