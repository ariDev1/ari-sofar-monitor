#!/usr/bin/env python3
"""Synthetic tests for analyze_ari_reproduction_20261223.py."""
from __future__ import annotations

import importlib.util
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def load_module():
    path = Path(__file__).with_name('analyze_ari_reproduction_20261223.py')
    spec = importlib.util.spec_from_file_location('ari_reproduction_analyzer', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


class Telemetry:
    def __init__(self, maps):
        self.maps = maps


def synthetic_chronology():
    t0 = datetime(2026, 12, 23, 20, 27, 13, 580223, tzinfo=timezone.utc)
    restore_t = datetime(2026, 12, 23, 21, 13, 54, 709725, tzinfo=timezone.utc)
    apply_t = datetime(2026, 12, 23, 21, 15, 5, 375970, tzinfo=timezone.utc)
    old_start = datetime(2026, 12, 23, 20, 20, 20, 717490, tzinfo=timezone.utc)
    old_end = datetime(2026, 12, 23, 21, 13, 54, 862898, tzinfo=timezone.utc)
    new_start = datetime(2026, 12, 23, 21, 14, 39, 756966, tzinfo=timezone.utc)
    return {
        'sessions': [
            {'session_id': 'old', 'started_at': iso(old_start), 'finished_at': iso(old_end), 'status': 'ended_after_physical_restoration'},
            {'session_id': 'new', 'started_at': iso(new_start), 'finished_at': None, 'status': 'in_progress'},
        ],
        'physical_commands': [
            {'recorded_at': iso(t0), 'session_id': 'old', 'command_type': 'prepare_combined_passive_target',
             'proposed_value': {'gdes_w': -100, 'blo_w': 250, 'bup_w': 400},
             'readback_observed_at': iso(t0)},
            {'recorded_at': iso(t0 + timedelta(seconds=30.5)), 'session_id': 'old', 'command_type': 'prepare_combined_passive_target',
             'proposed_value': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
             'readback_observed_at': iso(t0 + timedelta(seconds=30.5))},
            {'recorded_at': iso(restore_t), 'session_id': 'old', 'command_type': 'prepare_combined_passive_target',
             'proposed_value': {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0},
             'readback_observed_at': iso(restore_t)},
            {'recorded_at': iso(apply_t), 'session_id': 'new', 'command_type': 'prepare_combined_passive_target',
             'proposed_value': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
             'readback_observed_at': iso(apply_t)},
        ],
        'control_events': [], 'physical_events': [], 'event_counts': {},
    }


def test_transition_derivation(mod):
    ch = synthetic_chronology()
    tr = mod.derive_transition(ch)
    assert tr['restore_command']['proposed_value'] == {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0}
    assert tr['apply_command']['session_id'] == 'new'
    assert tr['last_high_blo_before_apply']['proposed_value']['blo_w'] == 250
    assert tr['new_session_command_count'] == 1
    assert tr['new_session_high_blo_command_count'] == 0
    assert abs(tr['elapsed']['restore_readback_to_apply_readback_s'] - 70.666) < 1e-3
    assert abs(tr['elapsed']['old_session_end_to_new_session_start_s'] - 44.894) < 1e-3
    assert abs(tr['elapsed']['prior_high_blo_readback_to_new_apply_s'] - 2871.796) < 1e-2


def test_transition_cycles(mod):
    restore_t = datetime(2026, 12, 23, 21, 13, 54, 709725, tzinfo=timezone.utc)
    apply_t = datetime(2026, 12, 23, 21, 15, 5, 375970, tzinfo=timezone.utc)
    times = [
        restore_t - timedelta(seconds=1),
        restore_t + timedelta(seconds=0.5),
        restore_t + timedelta(seconds=2.35),
        restore_t + timedelta(seconds=3.0),
        apply_t - timedelta(seconds=0.5),
        apply_t + timedelta(seconds=0.43),
        apply_t + timedelta(seconds=2.416),
        apply_t + timedelta(seconds=3.0),
    ]
    bat = {times[0]: 100.0, times[1]: 100.0, times[2]: 0.0, times[3]: 0.0,
           times[4]: 0.0, times[5]: 0.0, times[6]: 100.0, times[7]: 100.0}
    inv = {t: (10.0 if bat[t] == 0 else -80.0) for t in times}
    pcc = {t: (-50.0 if bat[t] == 0 else -150.0) for t in times}
    tel = Telemetry({'battery1_power': bat, 'inverter_active_power_total': inv,
                     'pcc_active_power_total': pcc})
    tr = synthetic_chronology()
    tr = mod.derive_transition(tr)
    out = mod.transition_cycles(tel, tr)
    assert out['first_sample_after_restore']['battery_power_w'] == 100.0
    assert abs(out['first_zero_battery_after_restore']['dt_s'] - 2.35) < 1e-3
    assert abs(out['first_100w_battery_after_apply']['dt_s'] - 2.416) < 1e-3
    idle = out['idle_between_restore_and_apply']
    assert idle['n_cycles'] == 3
    assert idle['all_battery_power_zero'] is True
    assert idle['battery_power']['mean'] == 0.0
    assert idle['inverter_active_power']['mean'] == 10.0
    assert idle['pcc_active_power']['mean'] == -50.0


def test_window_and_outputs(mod):
    t = datetime(2026, 12, 23, 21, 14, 30, tzinfo=timezone.utc)
    maps = {}
    for name, value in [
        ('battery1_power', 0.0), ('battery1_voltage', 397.0), ('battery1_current', 0.01),
        ('battery1_temperature', 7.0), ('battery1_soc', 70.0),
        ('inverter_active_power_total', 10.0), ('pcc_active_power_total', -50.0),
        ('active_power_load_system_reported', 60.0), ('dc_bus_voltage', 675.0),
        ('ac_voltage_l1', 225.0), ('ac_voltage_l2', 225.0), ('ac_voltage_l3', 227.0),
        ('ac_frequency', 49.98), ('pcc_current_l1', 11.0), ('pcc_current_l2', 10.9),
        ('pcc_current_l3', 11.0), ('inverter_current_l1', 1.1),
        ('inverter_current_l2', 1.2), ('inverter_current_l3', 1.2),
        ('inverter_active_power_l1', 0.0), ('inverter_active_power_l2', 0.0),
        ('inverter_active_power_l3', 0.0), ('pv1_power', 0.0), ('pv2_power', 0.0),
        ('load_active_power_total', 239.0),
    ]:
        maps[name] = {t: value}
    tel = Telemetry(maps)
    wm = mod.compact_window(tel, t, t)
    assert wm['n_cycles'] == 1
    assert wm['metrics']['battery1_power']['mean'] == 0.0
    assert wm['metrics']['pcc_active_power_total']['mean'] == -50.0
    # Output writer accepts a compact result without real private files.
    result = {
        'windows': {'synthetic': wm},
        'audit_chronology': {'physical_commands': [{
            'recorded_at': '2026-12-23T21:15:05Z', 'session_id': 's',
            'command_type': 'prepare_combined_passive_target',
            'proposed_value': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
            'readback_raw_words': [65535, 65436, 0, 100, 0, 400],
            'readback_match': True, 'readback_observed_at': '2026-12-23T21:15:05Z',
            'raw_request_hex': '00', 'raw_response_hex': '00',
            'outcome': 'ok', 'physical_transmission': 1, 'gateway_processing_ms': 1.0,
        }]},
    }
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        mod.write_outputs(result, out)
        assert (out / 'summary.json').exists()
        assert (out / 'command_chronology.csv').read_text().startswith('recorded_at,')
        assert '0.0' in (out / 'operating_points.csv').read_text()
        parsed = json.loads((out / 'summary.json').read_text())
        assert parsed['windows']['synthetic']['n_cycles'] == 1


def test_emonio_summary(mod):
    with tempfile.TemporaryDirectory() as td:
        b = Path(td)
        rec = b / 'emonio-recording-snapshot'
        rec.mkdir()
        (rec / 'session.json').write_text(json.dumps({'session_id': 's'}))
        (rec / 'measurements.csv').write_text(
            'record_utc,quality\n'
            '2026-12-23T20:33:08.112918+00:00,VALID\n'
            '2026-12-23T20:53:08.149926+00:00,VALID\n')
        out = mod.emonio_snapshot_summary(b)
        assert out['available'] is True
        assert out['n_valid'] == 2
        assert out['covers_new_reproduction_2115z'] is False



def test_direct_schedule_history_review(mod):
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / 'audit.sqlite'
        con = mod.sqlite3.connect(db)
        con.execute('CREATE TABLE physical_commands (recorded_at TEXT, session_id TEXT, device_id TEXT, command_type TEXT, payload_json TEXT)')
        rows = [
            ('2026-12-23T10:00:00+00:00', {'energy_storage_mode': 3}),
            ('2026-12-23T10:01:00+00:00', {'gdes_w': -100, 'blo_w': 250, 'bup_w': 400}),
            ('2026-12-23T10:02:00+00:00', {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0}),
            ('2026-12-23T10:03:00+00:00', {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400}),
            ('2026-12-23T10:04:00+00:00', {'energy_storage_mode': 0}),
            ('2026-12-23T10:05:00+00:00', {'energy_storage_mode': 3}),
            ('2026-12-23T10:06:00+00:00', {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0}),
            ('2026-12-23T10:07:00+00:00', {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400}),
        ]
        for index, (stamp, payload) in enumerate(rows):
            con.execute('INSERT INTO physical_commands VALUES (?,?,?,?,?)',
                        (stamp, 'session', 'inverter_home',
                         'prepare_combined_passive_target', json.dumps({'proposed_value': payload})))
        con.commit(); con.close()
        out = mod.review_direct_schedule_transitions(db)
        assert out['direct_zero_schedule_to_target_count'] == 2
        assert out['direct_zero_schedule_to_target_without_prior_high_blo_count'] == 1
        assert out['can_distinguish_persistent_activation_from_direct_step'] is True
        without = out['direct_zero_schedule_to_target'][1]
        assert without['preceding_high_blo_since_mode3_entry'] is None
        assert without['previous_schedule'] == [0, 0, 0]


def main():
    mod = load_module()
    tests = [test_transition_derivation, test_transition_cycles, test_window_and_outputs, test_emonio_summary, test_direct_schedule_history_review]
    for fn in tests:
        fn(mod)
        print(f'passed {fn.__name__}')
    print(f'{len(tests)} ARI reproduction analyzer synthetic tests passed')


if __name__ == '__main__':
    main()
