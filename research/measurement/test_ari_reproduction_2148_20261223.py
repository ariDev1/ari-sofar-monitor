#!/usr/bin/env python3
"""Synthetic tests for analyze_ari_reproduction_2148_20261223.py."""
from __future__ import annotations

import importlib.util
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def load_module():
    path = Path(__file__).with_name('analyze_ari_reproduction_2148_20261223.py')
    spec = importlib.util.spec_from_file_location('ari_reproduction_2148_analyzer', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def T(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def test_screenshot_geometry(mod):
    geo = mod.screenshot_geometry()
    a, b = geo['2031'], geo['2148']
    assert a['difference_sofar_import_minus_emonio_active_w'] == 151.1358
    assert b['difference_sofar_import_minus_emonio_active_w'] == 150.9996
    assert abs(a['equivalent_phase_angle_deg_at_emonio_q'] - 0.995034) < 1e-5
    assert abs(b['equivalent_phase_angle_deg_at_emonio_q'] - 1.024025) < 1e-5
    assert abs(geo['comparison']['difference_2148_minus_2031_w'] - (-0.1362)) < 1e-4
    assert abs(geo['comparison']['angle_change_deg'] - 0.028991) < 1e-5
    assert abs(b['q_times_tan_1deg_w'] - 147.4563) < 1e-3
    assert abs(a['q_times_tan_1deg_w'] - 151.8903) < 1e-3
    assert abs(b['hypot_p_q_va'] - 8447.7694) < 1e-3
    assert abs(b['calculated_pf_p_over_s'] - 0.001065) < 1e-5


def test_transition_samples(mod):
    readback = T('2026-12-23T21:48:27.950274Z')
    times = [
        readback + timedelta(seconds=0.5),
        readback + timedelta(seconds=1.2),
        readback + timedelta(seconds=2.452),
        readback + timedelta(seconds=3.0),
    ]
    bat = {times[0]: 0.0, times[1]: 20.0, times[2]: 100.0, times[3]: 100.0}
    inv = {t: 0.0 for t in times}
    pcc = {t: -60.0 for t in times}

    class Tel:
        maps = {'battery1_power': bat,
                'inverter_active_power_total': inv,
                'pcc_active_power_total': pcc}
    commands = [{
        'recorded_at': '2026-12-23T21:48:27.950877+00:00',
        'session_id': 'new', 'command_type': 'prepare_combined_passive_target',
        'proposed_value': {'gdes_w': 0, 'blo_w': 100, 'bup_w': 300},
        'readback_raw_words': [0, 0, 0, 100, 0, 300],
        'readback_match': True,
        'readback_observed_at': '2026-12-23T21:48:27.950274+00:00',
    }]
    out = mod.transition_samples(Tel(), commands)[0]
    assert out['first_zero_battery']['battery_power_w'] == 0.0
    assert out['first_100w_battery']['battery_power_w'] == 100.0
    assert abs(out['first_100w_battery']['dt_s'] - 2.452) < 1e-3
    assert out['readback_raw_words'] == [0, 0, 0, 100, 0, 300]


def test_emonio_snapshot_does_not_claim_coverage(mod):
    with tempfile.TemporaryDirectory() as td:
        b = Path(td)
        rec = b / 'emonio-recording-snapshot' / 'session-a'
        rec.mkdir(parents=True)
        (rec / 'session.json').write_text(json.dumps({'session_id': 's'}))
        (rec / 'measurements.csv').write_text(
            'record_utc,quality\n'
            '2026-12-23T20:33:08.112918+00:00,VALID\n'
            '2026-12-23T20:53:08.149926+00:00,VALID\n')
        out = mod.emonio_available_snapshot(b)
        assert out['available'] is True
        assert out['snapshots'][0]['n_valid'] == 2
        assert out['snapshots'][0]['covers_2148z'] is False
        assert 'does not cover' in out['note']


def main():
    mod = load_module()
    tests = [test_screenshot_geometry, test_transition_samples, test_emonio_snapshot_does_not_claim_coverage]
    for fn in tests:
        fn(mod)
        print(f'passed {fn.__name__}')
    print(f'{len(tests)} 2148 reproduction analyzer synthetic tests passed')


if __name__ == '__main__':
    main()
