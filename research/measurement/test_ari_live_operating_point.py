#!/usr/bin/env python3
"""Synthetic offline checks for analyze_ari_live_operating_point.py."""
from __future__ import annotations

import gzip
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_ari_live_operating_point as a  # noqa: E402


def write_jsonl_gz(path: Path, rows):
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + '\n')


def make_bundle(root: Path) -> Path:
    b = root / 'ari-live-operating-point-test'
    tele = b / 'telemetry'
    audit = b / 'audit'
    rec = b / 'recovery-snapshots'
    api = b / 'api'
    for d in (tele, audit, rec, api):
        d.mkdir(parents=True)
    # Two states: pre-trigger low charge (battery +10 W, PCC -50 W),
    # then verified post-trigger Gdes change giving the candidate point.
    base = a.parse_ts('2026-12-22T14:45:55+00:00')
    cycles, measurements = [], []
    mid = 0
    raw_words = {
        'battery1_power': lambda v: [int(v)],
        'inverter_active_power_total': lambda v: [int(v) % 65536],
        'pcc_active_power_total': lambda v: [int(v) % 65536],
        'load_active_power_total': lambda v: [int(v / 10)],
        'pv1_power': lambda v: [0],
        'pv2_power': lambda v: [0],
        'battery1_current': lambda v: [int(round(v * 100)) % 65536],
        'battery1_voltage': lambda v: [4000],
        'dc_bus_voltage': lambda v: [6758],
        'active_power_load_system_reported': lambda v: [0],
    }
    def add_cycle(offset_s, bat, inv, pcc, load=160):
        nonlocal mid
        t = base.timestamp() + offset_s
        ts = a.datetime.fromtimestamp(t, a.UTC).isoformat()
        cid = f'c{int(offset_s)}'
        cycles.append({'cycle_id': cid, 'device_id': a.DEVICE,
                       'started_at': ts, 'completed_at': ts,
                       'communication_outcome': 'success', 'overrun': 0})
        vals = {
            'battery1_power': bat, 'inverter_active_power_total': inv,
            'pcc_active_power_total': pcc, 'load_active_power_total': load,
            'pv1_power': 0, 'pv2_power': 0, 'battery1_current': bat / 400.0,
            'battery1_voltage': 400.0, 'dc_bus_voltage': 675.8,
            'active_power_load_system_reported': 0,
        }
        for name, val in vals.items():
            mid += 1
            measurements.append({
                'measurement_id': mid, 'cycle_id': cid, 'device_id': a.DEVICE,
                'name': name, 'value': val, 'unit': 'W',
                'raw_words_json': json.dumps(raw_words[name](val)),
                'response_received_at': ts,
            })
    # Baseline/pre-command 8 s.
    for i in range(8):
        add_cycle(i, 10.0, 10.0, -50.0)
    # Command at +9 s sets Blo 50 (mode already 3 in baseline).
    for i in range(9, 15):
        add_cycle(i, 10.0, 10.0, -50.0)
    # Command at +16 s changes Gdes only; candidate point follows.
    for i in range(16, 26):
        add_cycle(i, 77.67, -59.64, 0.0)
    write_jsonl_gz(tele / 'cycles.jsonl.gz', cycles)
    write_jsonl_gz(tele / 'measurements.jsonl.gz', measurements)
    write_jsonl_gz(tele / 'blocks.jsonl.gz', [])
    write_jsonl_gz(tele / 'auxiliary_snapshots.jsonl.gz', [])
    write_jsonl_gz(tele / 'auxiliary_blocks.jsonl.gz', [])
    write_jsonl_gz(tele / 'auxiliary_values.jsonl.gz', [])
    # Recovery baseline.
    recovery = {
        'audit_session_id': 's1', 'session_id': 's1',
        'captured_at': '2026-12-22T14:45:50+00:00',
        'original_values': {
            'energy_storage_mode': 3, 'gdes_w': 0, 'blo_w': 50, 'bup_w': 400,
            'power_control_flags': 0, 'active_export_limit_raw': 1000,
            'active_import_limit_raw': 1000, 'reactive_power_setpoint_raw': 0,
            'power_factor_setpoint_raw': 100, 'feed_in_limitation_mode': 0,
            'feed_in_power_limit_w': 0, 'remote_on_off': 1,
        },
        'original_raw_words': {},
    }
    (rec / 's1.json').write_text(json.dumps(recovery))
    (api / 'control-ari.json').write_text(json.dumps({
        'control_enabled': True, 'control_allowed': True,
        'session_active': True, 'parameters': [],
    }))
    # Minimal audit DB with two verified commands.
    db = sqlite3.connect(audit / 'control-audit.sqlite')
    db.executescript('''
      CREATE TABLE control_sessions (session_id TEXT, started_at TEXT, finished_at TEXT,
        device_id TEXT, status TEXT);
      CREATE TABLE physical_commands (command_audit_id INTEGER, session_id TEXT,
        recorded_at TEXT, command_type TEXT, device_id TEXT, payload_json TEXT,
        validation_result_json TEXT, transmission_result_json TEXT, readback_json TEXT,
        electrical_before_json TEXT, electrical_after_json TEXT,
        restoration_outcome_json TEXT, physical_transmission INTEGER,
        execution_classification TEXT);
      CREATE TABLE physical_audit_events (session_id TEXT, created_at TEXT,
        sequence INTEGER, event_type TEXT, payload_json TEXT);
    ''')
    db.execute('INSERT INTO control_sessions VALUES (?,?,?,?,?)',
               ('s1', '2026-12-22T14:45:55+00:00', None, a.DEVICE, 'in_progress'))
    def add_cmd(cid, t, typ, raw, decoded):
        rb = {'match': True, 'raw_words': raw, 'value': decoded, 'decoded': decoded}
        db.execute('INSERT INTO physical_commands VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (cid, 's1', t, f'prepare_{typ}', a.DEVICE,
                    json.dumps({'register_address': 4487, 'raw_encoded_words': raw}),
                    '{}', json.dumps({'request_status': 'success', 'applied': True}),
                    json.dumps(rb), '{}', '{}', '{}', 1, 'physical_inverter_commissioning'))
    # +9 s command sets Blo=50 unchanged; ensure a change at +9? Use first command
    # at +9 changes Blo from 0 to 50 so it is a real transition.
    recovery['original_values']['blo_w'] = 0
    (rec / 's1.json').write_text(json.dumps(recovery))
    add_cmd(1, '2026-12-22T14:46:04+00:00', 'combined_passive_target',
            [0, 0, 0, 50, 0, 400], {'gdes_w': 0, 'blo_w': 50, 'bup_w': 400})
    add_cmd(2, '2026-12-22T14:46:11+00:00', 'combined_passive_target',
            [0, 100, 0, 50, 0, 400], {'gdes_w': 100, 'blo_w': 50, 'bup_w': 400})
    db.commit()
    db.close()
    return b


def main():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        b = make_bundle(root)
        args = SimpleNamespace(pcc_strict_w=10.0, pcc_relaxed_w=20.0,
                               min_sustained_s=2.0, max_gap_s=3.0,
                               settle_tolerance_w=20.0,
                               evidence_root=str(root),
                               output_dir=str(root / 'out'))
        s = a.build_summary([b], args)
        assert s['candidate_intervals']['strict_pcc_le_10w'], s
        cand = s['candidate_intervals']['strict_pcc_le_10w'][0]
        assert cand['configuration']['gdes_w'] == 100.0
        assert abs(cand['stats']['metrics']['battery_power_w']['mean'] - 77.67) < 1e-6
        assert len(s['reproducibility']['chronological_commands']) == 2
        assert s['reproducibility']['chronological_commands'][0]['readback_match'] is True
        assert len(s['gdes_sensitivity']['independent_gdes_transitions']) == 1
        g = s['gdes_sensitivity']['independent_gdes_transitions'][0]
        assert g['delta_gdes_w'] == 100.0
        assert abs(g['delta_battery_w'] - 67.67) < 1e-6
        cmp = s['labor_comparison_best_candidate']['differences_ari_minus_labor']
        assert abs(cmp['battery_power_w']) < 1e-6
        a.write_outputs(s, Path(args.output_dir))
        assert (Path(args.output_dir) / 'timeline.csv').is_file()
    print('ARI live operating-point analyzer synthetic tests passed.')


if __name__ == '__main__':
    main()
