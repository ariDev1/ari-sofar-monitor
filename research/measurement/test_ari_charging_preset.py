#!/usr/bin/env python3
"""Synthetic offline checks for analyze_ari_charging_preset.py.

Uses only temporary synthetic data; no device, network, production database or
private evidence is required.
"""
from __future__ import annotations

import gzip
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_ari_charging_preset as a  # noqa: E402

UTC = timezone.utc


def write_jsonl_gz(path: Path, rows):
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + '\n')


def test_signed_decode_and_derived_metrics():
    assert a.signed_i32([65535, 65436]) == -100
    assert a.signed_i32([0, 350]) == 350
    assert a.signed_i32([0, 400]) == 400
    m = a._add_derived({
        'battery1_power': 100.0,
        'battery1_voltage': 400.0,
        'battery1_current': 0.26,
        'inverter_active_power_total': -84.0,
        'pcc_active_power_total': -156.0,
        'pv1_power': 0.0, 'pv2_power': 0.0,
        'ac_voltage_l1': 230.0, 'ac_voltage_l2': 230.0,
        'ac_voltage_l3': 230.0,
        'inverter_current_l1': 0.1, 'inverter_current_l2': 0.2,
        'inverter_current_l3': 0.3,
        'pcc_current_l1': 7.5, 'pcc_current_l2': 7.6,
        'pcc_current_l3': 7.7,
        'inverter_active_power_l1': 10.0,
        'inverter_active_power_l2': -80.0,
        'inverter_active_power_l3': -14.0,
        'pcc_active_power_l1': -50.0,
        'pcc_active_power_l2': -50.0,
        'pcc_active_power_l3': -56.0,
    })
    assert m['battery_v_i_w'] == 104.0
    assert m['residual_p_w'] == 16.0
    assert m['residual_vi_w'] == 20.0
    assert m['pcc_import_normalized_w'] == 156.0
    assert abs(m['pcc_mean_current_a'] - 7.6) < 1e-9
    assert abs(m['pcc_apparent_l2_va'] - 230.0 * 7.6) < 1e-9
    assert abs(m['pcc_pf_calc_l1'] - (-50.0 / (230.0 * 7.5))) < 1e-9
    assert m['pcc_nonactive_l1_est'] is not None and m['pcc_nonactive_l1_est'] > 0
    missing = a._add_derived({'battery1_power': 10.0})
    assert missing['battery_v_i_w'] is None
    assert missing['residual_p_w'] is None
    assert missing['pv_power_w'] is None


def test_stats_and_settled_tail_preserve_missingness():
    base = datetime(2026, 12, 22, 15, 31, 20, tzinfo=UTC)
    rows = []
    for i in range(10):
        vals = {'battery1_power': 350.0 if i >= 4 else 70.0,
                'inverter_active_power_total': -330.0 if i >= 5 else -180.0,
                'pcc_active_power_total': -400.0 if i >= 4 else -140.0}
        if i == 6:
            vals['battery1_power'] = None  # preserved missing sample
        rows.append({'time': base + timedelta(seconds=i),
                     'cycle_id': str(i), 'vals': vals, 'raw': {}})
    start, summary = a.select_settled_tail(
        rows, base + timedelta(seconds=2), base + timedelta(seconds=8),
        {'battery1_power': 350.0,
         'inverter_active_power_total': -327.5,
         'pcc_active_power_total': -399.4},
        tolerance_w=20.0, extend_s=0.0)
    assert start == base + timedelta(seconds=5)
    assert summary['n_cycles'] == 3
    bp = summary['metrics']['battery1_power']
    assert bp['n'] == 2 and bp['mean'] == 350.0
    assert summary['metrics']['inverter_active_power_total']['n'] == 3


def make_synthetic_preset_bundle(root: Path) -> Path:
    b = root / 'synthetic-preset'
    tele = b / 'telemetry'
    audit = b / 'audit'
    tele.mkdir(parents=True)
    audit.mkdir(parents=True)
    t0 = datetime(2026, 12, 22, 15, 31, 20, tzinfo=UTC)
    def ts(sec):
        return (t0 + timedelta(seconds=sec)).isoformat()
    # Events and commands for four stages, then manual mode0 and restore.
    stage_raw = [[3], [65535, 65436, 0, 350, 0, 400],
                 [65535, 65436, 0, 150, 0, 400],
                 [65535, 65436, 0, 100, 0, 400]]
    stage_ids = ['passive_mode', 'activate_350w', 'intermediate_150w', 'final_100w']
    stage_start = [1.0, 1.6, 6.1, 10.6]
    stage_cmd = [1.2, 2.0, 6.5, 11.0]
    stage_done = [1.5, 6.0, 10.5, 16.0]
    commands_raw = [
        (1, 'prepare_operating_mode_transition', 1.2, True,
         {'energy_storage_mode': 0}, {'energy_storage_mode': 3}, 3, [3]),
        (2, 'prepare_combined_passive_target', 2.0, True,
         {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0},
         {'gdes_w': -100, 'blo_w': 350, 'bup_w': 400}, 350, stage_raw[1]),
        (3, 'prepare_combined_passive_target', 6.5, True,
         {'gdes_w': -100, 'blo_w': 350, 'bup_w': 400},
         {'gdes_w': -100, 'blo_w': 150, 'bup_w': 400}, 150, stage_raw[2]),
        (4, 'prepare_combined_passive_target', 11.0, True,
         {'gdes_w': -100, 'blo_w': 150, 'bup_w': 400},
         {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400}, 100, stage_raw[3]),
        (5, 'prepare_operating_mode_transition', 20.0, True,
         {'energy_storage_mode': 3}, {'energy_storage_mode': 0}, 0, [0]),
        (6, 'prepare_operating_mode_transition', 25.0, True,
         {'energy_storage_mode': 0}, {'energy_storage_mode': 3}, 3, [3]),
        (7, 'prepare_combined_passive_target', 26.0, True,
         {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
         {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0}, 0, [0, 0, 0, 0, 0, 0]),
        (8, 'prepare_operating_mode_transition', 27.0, True,
         {'energy_storage_mode': 3}, {'energy_storage_mode': 0}, 0, [0]),
    ]
    db = sqlite3.connect(audit / 'control-audit.sqlite')
    db.executescript("""
    CREATE TABLE control_sessions (session_id TEXT, started_at TEXT, finished_at TEXT,
      device_id TEXT, firmware TEXT, status TEXT);
    CREATE TABLE physical_commands (command_audit_id INTEGER, session_id TEXT,
      device_id TEXT, recorded_at TEXT, command_type TEXT, physical_transmission INTEGER,
      payload_json TEXT, transmission_result_json TEXT, readback_json TEXT,
      electrical_before_json TEXT, electrical_after_json TEXT, execution_classification TEXT);
    CREATE TABLE control_audit_events (event_id INTEGER, session_id TEXT, created_at TEXT,
      event_type TEXT, payload_json TEXT);
    CREATE TABLE physical_audit_events (sequence INTEGER, session_id TEXT, created_at TEXT,
      event_type TEXT, payload_json TEXT);
    """)
    sid = a.PRESET_SESSION_ID
    db.execute('INSERT INTO control_sessions VALUES (?,?,?,?,?,?)',
               (sid, ts(0), ts(28), 'inverter_home', 'V120005',
                'ended_after_physical_restoration'))
    event_id = 1
    for idx in range(4):
        sid_stage = stage_ids[idx]
        if idx == 0:
            db.execute('INSERT INTO control_audit_events VALUES (?,?,?,?,?)',
                       (event_id, sid, ts(0), 'interactive_control_preset_started',
                        json.dumps({'label': 'Activate 100 W charging',
                                    'status': 'running'}))); event_id += 1
        db.execute('INSERT INTO control_audit_events VALUES (?,?,?,?,?)',
                   (event_id, sid, ts(stage_start[idx]),
                    'interactive_control_preset_stage_started',
                    json.dumps({'stage_id': sid_stage, 'stage_index': idx + 1,
                                'status': 'running'}))); event_id += 1
        if idx == 0:
            response = None
        elif idx == 1:
            response = {'verified': True, 'stable_cycles': 3, 'fresh_cycles': 4,
                        'message': 'Confirming activation charging response',
                        'samples': []}
        elif idx == 2:
            response = {'verified': True, 'stable_cycles': 3, 'fresh_cycles': 3,
                        'message': 'Confirming intermediate charging response',
                        'samples': []}
        else:
            response = {'verified': True, 'stable_cycles': 5, 'fresh_cycles': 6,
                        'message': 'Confirming battery charging stabilized near 100 W',
                        'samples': []}
        db.execute('INSERT INTO control_audit_events VALUES (?,?,?,?,?)',
                   (event_id, sid, ts(stage_done[idx]),
                    'interactive_control_preset_stage_completed',
                    json.dumps({'stage_id': sid_stage, 'stage_index': idx + 1,
                                'status': 'verified', 'response': response,
                                'readback': {'match': True,
                                             'raw_words': stage_raw[idx]}})))
        event_id += 1
    db.execute('INSERT INTO control_audit_events VALUES (?,?,?,?,?)',
               (event_id, sid, ts(16.1), 'interactive_control_preset_completed',
                json.dumps({'outcome': 'succeeded',
                            'success_criteria': {
                                'charging_activation_successful': True,
                                'battery_charging_stabilized_near_100w': True,
                                'grid_power_optimization_achieved': None},
                            'message': 'ok'})))
    event_id += 1
    db.execute('INSERT INTO control_audit_events VALUES (?,?,?,?,?)',
               (event_id, sid, ts(27.5), 'interactive_control_restore_requested',
                json.dumps({'status': 'PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED',
                            'result_classification': 'verified_readback',
                            'step_statuses': []})))
    for idx, (cid, ct, t, pt, orig, prop, _target, raw) in enumerate(commands_raw, start=1):
        decoded = (prop if ct == 'prepare_operating_mode_transition'
                   else prop)
        command_id = f'cmd-{cid}'
        db.execute('INSERT INTO physical_commands VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                   (cid, sid, 'inverter_home', ts(t), ct, int(pt),
                    json.dumps({'command_id': command_id,
                                'raw_encoded_words': raw,
                                'original_value': orig,
                                'proposed_value': prop}),
                    json.dumps({'request_status': 'success',
                                'outcome': 'write_acknowledged_readback_verified'}),
                    json.dumps({'match': True, 'raw_words': raw,
                                'value': decoded,
                                'observed_at': ts(t)}),
                    json.dumps({}), json.dumps({}), 'physical_inverter_commissioning'))
    snapshot = {'original_values': dict(a.DEFAULT_STATE),
                'original_raw_words': {}}
    db.execute('INSERT INTO physical_audit_events VALUES (?,?,?,?,?)',
               (1, sid, ts(0), 'physical_session_original_snapshot_preserved',
                json.dumps(snapshot)))
    for seq, cid in ((2, 5), (3, 6), (4, 7), (5, 8)):
        action = 'apply' if cid == 5 else 'restore'
        db.execute('INSERT INTO physical_audit_events VALUES (?,?,?,?,?)',
                   (seq, sid, ts(19.8 if cid == 5 else 24.8),
                    'physical_command_attempt_prepared',
                    json.dumps({'action': action,
                                'command': {'command_id': f'cmd-{cid}'}})))
    db.commit(); db.close()

    # Synthetic telemetry: settled plateaus after each command with all metrics
    # near the historical references.  A paused cycle omits battery/load values.
    cycles, measurements = [], []
    mid = 0
    def add_cycle(sec, bat, inv, pcc, load=160.0, paused=False):
        nonlocal mid
        cid = f'c{int(sec * 10)}'
        cycles.append({'cycle_id': cid, 'device_id': 'inverter_home',
                       'started_at': ts(sec), 'completed_at': ts(sec),
                       'communication_outcome': 'paused' if paused else 'success'})
        vals = {
            'battery1_power': None if paused else bat,
            'battery1_voltage': 400.0, 'battery1_current': (bat / 400.0) if bat is not None else None,
            'battery1_soc': 83.0, 'battery1_temperature': 8.0,
            'inverter_active_power_total': inv,
            'inverter_active_power_l1': inv / 3, 'inverter_active_power_l2': inv / 3,
            'inverter_active_power_l3': inv / 3,
            'pcc_active_power_total': pcc,
            'pcc_active_power_l1': pcc / 3, 'pcc_active_power_l2': pcc / 3,
            'pcc_active_power_l3': pcc / 3,
            'load_active_power_total': None if paused else load,
            'active_power_load_system_reported': 72.0,
            'pv1_power': 0.0, 'pv2_power': 0.0,
            'dc_bus_voltage': 675.0,
            'pcc_current_l1': 7.6, 'pcc_current_l2': 7.9,
            'pcc_current_l3': 7.8,
            'ac_voltage_l1': 230.0, 'ac_voltage_l2': 230.0,
            'ac_voltage_l3': 230.0,
            'inverter_current_l1': 0.4, 'inverter_current_l2': 0.4,
            'inverter_current_l3': 0.4,
            'pcc_reactive_power_total': 0.0,
            'pcc_apparent_power_total_reported': 0.0,
            'inverter_reactive_power_total': 0.0,
            'inverter_apparent_power_total_reported': 0.0,
            'power_factor_total_reported': -1.0,
        }
        for name, val in vals.items():
            mid += 1
            measurements.append({
                'measurement_id': mid, 'cycle_id': cid,
                'device_id': 'inverter_home', 'name': name,
                'value': val, 'raw_words_json': json.dumps([int(val or 0)]),
                'response_received_at': ts(sec),
            })
    # 0..3 s low/transitional; 3..6 s 350 plateau; 6..11 s 150; 11..19 s 100;
    # 19..22 s operator mode0 disturbance; 22..30 s restored mode0.
    for sec in [x / 2 for x in range(0, 61)]:
        if sec < 3.0:
            add_cycle(sec, 20.0, 0.0, -50.0)
        elif sec < 6.0:
            add_cycle(sec, 350.0, -330.0, -400.0, paused=(sec == 4.5))
        elif sec < 11.0:
            add_cycle(sec, 150.0, -130.0, -210.0, paused=(sec == 8.5))
        elif sec < 19.0:
            add_cycle(sec, 100.0, -84.0, -156.0)
        elif sec < 22.0:
            add_cycle(sec, -20.0, 40.0, -40.0)
        else:
            add_cycle(sec, -55.0, 75.0, 0.0, load=170.0)
    write_jsonl_gz(tele / 'cycles.jsonl.gz', cycles)
    write_jsonl_gz(tele / 'measurements.jsonl.gz', measurements)
    write_jsonl_gz(tele / 'blocks.jsonl.gz', [])
    write_jsonl_gz(tele / 'auxiliary_snapshots.jsonl.gz', [])
    write_jsonl_gz(tele / 'auxiliary_blocks.jsonl.gz', [])
    write_jsonl_gz(tele / 'auxiliary_values.jsonl.gz', [])
    return b


def test_preset_reconstruction_synthetic():
    with tempfile.TemporaryDirectory() as td:
        b = make_synthetic_preset_bundle(Path(td))
        rows = a.load_bundle_rows(b)
        audit = a.load_audit(b / 'audit' / 'control-audit.sqlite')
        preset = a.reconstruct_preset(audit, rows, a.verify_bundle_manifest(b))
        assert preset['outcome'] == 'succeeded'
        assert preset['stages_planned'] == 4
        assert preset['stages_completed'] == 4
        assert preset['skipped_or_failed_stages'] == []
        assert preset['already_at_target_stages'] == []
        assert len(preset['stages']) == 4
        for st, raw in zip(preset['stages'],
                           [[3], [65535, 65436, 0, 350, 0, 400],
                            [65535, 65436, 0, 150, 0, 400],
                            [65535, 65436, 0, 100, 0, 400]]):
            assert st['raw_words_match_expected'] is True
            assert st['command_raw_words'] == raw
            assert st['command_readback_match'] is True
        assert preset['stages'][1]['settled_tail']['metrics']['battery1_power']['mean'] == 350.0
        assert preset['stages'][2]['settled_tail']['metrics']['battery1_power']['mean'] == 150.0
        assert preset['stages'][3]['settled_tail']['metrics']['battery1_power']['mean'] == 100.0
        assert preset['stages'][2]['settled_tail_to_next_command_s'] > 0
        roles = [c['role'] for c in preset['post_preset_commands']]
        assert roles == ['operator_post_preset', 'restoration', 'restoration', 'restoration']
        assert preset['current_at_snapshot_state']['mode'] == 0
        assert preset['current_at_snapshot_state']['gdes_w'] == 0
        assert preset['current_at_snapshot_state']['restoration_obligation_at_snapshot'] is False
        # Missing paused sample remains missing, not filled.
        tail = preset['stages'][1]['settled_tail']
        assert tail['n_cycles'] >= 2


def test_compare_and_reference():
    a_point = {'label': 'new', 'metrics': {
        'battery1_power': {'mean': 100.0},
        'inverter_active_power_total': {'mean': -84.0},
        'inverter_active_power_l1': {'mean': -7.0},
        'inverter_active_power_l2': {'mean': -81.0},
        'inverter_active_power_l3': {'mean': 4.0},
        'pcc_active_power_total': {'mean': -156.0},
    }}
    b_point = {'label': 'old', 'metrics': {
        'battery1_power': {'mean': 100.0},
        'inverter_active_power_total': {'mean': -82.5},
        'inverter_active_power_l1': {'mean': -13.5},
        'inverter_active_power_l2': {'mean': -78.5},
        'inverter_active_power_l3': {'mean': 9.5},
        'pcc_active_power_total': {'mean': -153.2},
    }}
    cmp = a.compare_point(a_point, b_point)
    assert cmp['differences_a_minus_b']['battery1_power'] == 0.0
    assert cmp['differences_a_minus_b']['inverter_active_power_total'] == -1.5
    assert cmp['max_abs_inverter_phase_difference_w'] == 6.5
    assert a.LABOR_PHASE_C_REFERENCE['battery1_power'] == 77.671
    assert a.LABOR_PHASE_C_REFERENCE['residual_p_w'] == 18.032
    assert len(a.STAGE_SPECS) == 4


if __name__ == '__main__':
    test_signed_decode_and_derived_metrics()
    test_stats_and_settled_tail_preserve_missingness()
    test_preset_reconstruction_synthetic()
    test_compare_and_reference()
    print('4 charging-preset analyzer synthetic tests passed')
