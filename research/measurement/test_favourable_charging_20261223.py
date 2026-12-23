#!/usr/bin/env python3
"""Synthetic invariant tests for the favourable-charging 2026-12-23 analyzer."""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import math
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def load_module():
    path = Path(__file__).with_name('analyze_favourable_charging_20261223.py')
    spec = importlib.util.spec_from_file_location('favourable_charging_analyzer', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def synthetic_telemetry(mod):
    t0 = datetime(2026, 12, 23, 20, 33, 8, tzinfo=timezone.utc)
    series = {}
    times = [t0 + timedelta(seconds=i) for i in range(11)]
    for name, value in [
        ('battery1_power', 100.0), ('battery1_voltage', 400.0),
        ('battery1_current', 0.25), ('battery1_soc', 70.0),
        ('battery1_temperature', 7.0), ('battery1_soh', 100.0),
        ('inverter_active_power_total', -80.0),
        ('inverter_active_power_l1', -10.0),
        ('inverter_active_power_l2', -30.0),
        ('inverter_active_power_l3', -40.0),
        ('inverter_current_l1', 1.0), ('inverter_current_l2', 1.0),
        ('inverter_current_l3', 1.0),
        ('pcc_active_power_total', -150.0),
        ('pcc_active_power_l1', -50.0), ('pcc_active_power_l2', -50.0),
        ('pcc_active_power_l3', -50.0),
        ('pcc_current_l1', 10.0), ('pcc_current_l2', 10.0),
        ('pcc_current_l3', 10.0),
        ('ac_voltage_l1', 230.0), ('ac_voltage_l2', 230.0),
        ('ac_voltage_l3', 230.0), ('ac_frequency', 50.0),
        ('active_power_load_system_reported', 70.0),
        ('load_active_power_total', 230.0), ('load_active_power_l1', 100.0),
        ('load_active_power_l2', 70.0), ('load_active_power_l3', 60.0),
        ('pv1_power', 0.0), ('pv1_voltage', 0.0), ('pv1_current', 0.0),
        ('pv2_power', 0.0), ('pv2_voltage', 0.0), ('pv2_current', 0.0),
        ('dc_bus_voltage', 673.0),
        ('inverter_reactive_power_total', 0.0), ('pcc_reactive_power_total', 0.0),
        ('pcc_apparent_power_total_reported', 0.0),
        ('power_factor_total_reported', -1.0),
    ]:
        series[name] = [(t, value, None) for t in times]
    return mod.Telemetry(series, []), t0, times[-1]


def test_core_metrics(mod):
    tel, t0, t1 = synthetic_telemetry(mod)
    wm = mod.window_metrics(tel, t0, t1)
    assert wm['n_cycles'] == 11
    assert wm['metrics']['battery1_power']['mean'] == 100.0
    assert wm['metrics']['inverter_active_power_total']['mean'] == -80.0
    assert wm['metrics']['pcc_active_power_total']['mean'] == -150.0
    assert wm['metrics']['pv1_power']['mean'] == 0.0
    assert wm['derived']['battery_vi_w'] == 100.0
    assert wm['derived']['residual_p_bat_plus_inv_minus_pv_w'] == 20.0
    assert wm['derived']['ac_partition_inv_minus_pcc_minus_0x04af_w'] == 0.0
    assert wm['derived']['pcc_import_w_under_preserved_convention'] == 150.0
    assert abs(wm['phase_estimates']['estimated_apparent_total_va'] - 6900.0) < 1e-6
    assert abs(wm['phase_estimates']['estimated_pf_total'] - round(150.0 / 6900.0, 4)) < 1e-9
    # 10 s span, 100 W battery -> 0.27778 Wh
    assert abs(wm['energy_wh']['battery1_power']['energy_wh_rectangular_over_span']
               - round(100.0 * 10.0 / 3600.0, 4)) < 1e-9
    assert mod.classify_outcome(100.0) == 'tracking_high'
    assert mod.classify_outcome(50.0) == 'intermediate'
    assert mod.classify_outcome(12.0) == 'low_branch'
    assert mod.classify_outcome(None) == 'no_telemetry'


def test_operator_snapshot_angle(mod):
    op = mod.OPERATOR_EMONIO_2031Z
    diff = op['sofar_pcc_import_w_under_preserved_convention'] - op['total_active_w']
    angle = math.degrees(math.atan2(diff, abs(op['total_reactive_var'])))
    assert abs(diff - 151.1358) < 1e-6
    assert abs(angle - 0.9950337557) < 1e-6
    assert abs(op['total_active_w'] / op['total_apparent_va'] - 0.0021678) < 1e-5


def test_emonio_overlap_and_manifest(mod):
    tel, t0, t1 = synthetic_telemetry(mod)
    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td)
        rec = bundle / 'emonio-recording-20261223T203306Z'
        rec.mkdir()
        session = {
            'session_id': 'synthetic-session',
            'started_utc': '2026-12-23T20:33:06.810216+00:00',
            'application_version': 'x',
            'recording': {'interval_s': 5.0},
            'acquisition': {'interval_s': 2.0},
            'transport': {'register_map': 'synthetic', 'write_capability': False},
        }
        (rec / 'session.json').write_text(json.dumps(session))
        rows = []
        for i in range(3):
            t = (t0 + timedelta(seconds=2 * i)).isoformat()
            rows.append({
                'record_utc': t, 'cycle_id': str(i), 'quality': 'VALID',
                'A_vrms': 230.0, 'A_irms': 10.0, 'A_p': 5.0, 'A_q': -2300.0,
                'A_s': 2300.0, 'A_pf': 5.0 / 2300.0,
                'B_vrms': 230.0, 'B_irms': 10.0, 'B_p': 5.0, 'B_q': -2300.0,
                'B_s': 2300.0, 'B_pf': 5.0 / 2300.0,
                'C_vrms': 230.0, 'C_irms': 10.0, 'C_p': 5.0, 'C_q': -2300.0,
                'C_s': 2300.0, 'C_pf': 5.0 / 2300.0,
                'T_p': 15.0, 'T_q': -6900.0, 'T_s': 6900.0, 'T_pf': 15.0 / 6900.0,
                'T_freq': 50.0,
            })
        with (rec / 'measurements.csv').open('w', newline='') as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        # synthetic SOFAR observation window refers to last sample at t1
        em = mod.analyze_emonio(bundle, tel, {'window': {'last_sample_utc': t1.isoformat()}})
        assert em['available'] is True
        assert em['recording_snapshot']['covers_2031z_observation'] is False
        total = em['overlap_comparison']['total']
        assert total['emonio_active_w'] == 15.0
        assert total['sofar_pcc_import_w_preserved_convention'] == 150.0
        # overlap start is max(20:33:08.112918, first row 20:33:08) = t0;
        # synthetic rows only at t0, t0+2, t0+4 -> still in range
        assert abs(total['active_difference_emonio_minus_sofar_import_w'] - (-135.0)) < 1e-6
        assert abs(total['equivalent_phase_angle_deg_at_emonio_q']
                   - round(math.degrees(math.atan2(-135.0, 6900.0)), 4)) < 1e-9
        assert abs(em['overlap_comparison']['scale']['emonio_over_sofar_apparent_ratio'] - 1.0) < 1e-6
        # manifest verification check with two files
        (bundle / 'a.txt').write_text('alpha\n')
        (bundle / 'b.txt').write_text('beta\n')
        import hashlib
        lines = []
        for name in ('a.txt', 'b.txt'):
            h = hashlib.sha256((bundle / name).read_bytes()).hexdigest()
            lines.append(f'{h}  {name}')
        (bundle / 'SHA256SUMS').write_text('\n'.join(lines) + '\n')
        vm = mod.verify_bundle_manifest(bundle)
        assert vm['sha256_verified'] is True
        assert vm['sha256_entries_checked'] == 2
        (bundle / 'a.txt').write_text('tampered\n')
        vm2 = mod.verify_bundle_manifest(bundle)
        assert vm2['sha256_verified'] is False
        assert vm2['sha256_failures'] == ['hash:a.txt']


def test_interval_timeline(mod):
    tel, t0, t1 = synthetic_telemetry(mod)
    commands = [
        {'time_utc': (t0 + timedelta(seconds=3)).isoformat(),
         'command_type': 'prepare_combined_passive_target',
         'proposed_value': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
         'readback_value': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
         'readback_match': True},
    ]
    rows = mod.observation_timeline(tel, commands, t0, t1, initial_mode=3, initial_schedule=(0, 0, 0))
    assert len(rows) == 2
    assert rows[0]['duration_s'] == 3.0
    assert rows[1]['schedule_after_w'] == {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400}
    assert rows[1]['battery_power_w'] == 100.0


def main():
    mod = load_module()
    tests = [test_core_metrics, test_operator_snapshot_angle, test_emonio_overlap_and_manifest, test_interval_timeline]
    for fn in tests:
        fn(mod)
        print(f'passed {fn.__name__}')
    print(f'{len(tests)} favourable-charging analyzer synthetic tests passed')
    print('synthetic expected: battery=100 W inverter=-80 W pcc=-150 W residual=20 W '
          'battery_vi=100 W; operator angle=0.9950337558 deg')


if __name__ == '__main__':
    main()
