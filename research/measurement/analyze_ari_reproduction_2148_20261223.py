#!/usr/bin/env python3
"""Read-only analysis of the 2026-12-23 ~21:48 UTC ARI Passive reproduction.

Consumes preserved private JSONL/SQLite/screenshot metadata only; no device,
gateway, service, network or production database access. The operator
screenshots are external evidence and are kept distinct from persisted telemetry
and the available Emonio recording.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_favourable_charging_20261223 import (  # noqa: E402
    iso, load_telemetry, parse_ts, rnd, verify_bundle_manifest,
    window_metrics,
)

CONTRACT = 'ari_reproduction_2148_20261223_v1'
DEFAULT_BUNDLE = 'observation-20261223T2148Z-ari-reproduction'
CASE1_BUNDLE = 'observation-20261223T2031Z-ari-favourable-charging'
CASE2_BUNDLE = 'observation-20261223T2115Z-ari-reproduction'
CASE3_START = '2026-12-23T21:48:31+00:00'
CASE3_END = '2026-12-23T21:50:01+00:00'
SCREENSHOTS = {
    '2031': {
        'context': 'operator screenshot approximately 2026-12-23T20:31Z',
        'emonio_active_w': 18.8642,
        'emonio_reactive_var': -8701.7881,
        'emonio_apparent_va': 8701.8438,
        'emonio_pf': 0.0022,
        'sofar_pcc_raw_w': -170.0,
        'sofar_pcc_import_w': 170.0,
        'battery_power_w': 100.0,
        'inverter_ac_w': -90.0,
        'dc_input_reported_w': 0.0,
        'schedule': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
    },
    '2148': {
        'context': 'operator screenshot approximately 2026-12-23T21:48:27Z',
        'emonio_active_w': 9.0004,
        'emonio_reactive_var': -8447.7646,
        'emonio_apparent_va': 8447.8203,
        'emonio_pf': 0.0011,
        'sofar_pcc_raw_w': -160.0,
        'sofar_pcc_import_w': 160.0,
        'battery_power_w': 100.0,
        'inverter_ac_w': -90.0,
        'dc_input_reported_w': 0.0,
        'schedule': {'gdes_w': 0, 'blo_w': 100, 'bup_w': 300},
    },
}
WINDOWS = {
    'after_c45a_restore_zero': ('2026-12-23T21:45:56+00:00', '2026-12-23T21:47:31+00:00'),
    'intermediate_5c1b_0_100_400': ('2026-12-23T21:47:33+00:00', '2026-12-23T21:47:54+00:00'),
    'between_intermediate_and_new': ('2026-12-23T21:48:00+00:00', '2026-12-23T21:48:27+00:00'),
    'reproduction_2148_settled': (CASE3_START, CASE3_END),
}
COMPACT_NAMES = (
    'battery1_power', 'battery1_current', 'battery1_voltage',
    'battery1_temperature', 'battery1_soc', 'inverter_active_power_total',
    'inverter_active_power_l1', 'inverter_active_power_l2',
    'inverter_active_power_l3', 'pcc_active_power_total',
    'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
    'active_power_load_system_reported', 'load_active_power_total',
    'pv1_power', 'pv2_power', 'dc_bus_voltage', 'ac_voltage_l1',
    'ac_voltage_l2', 'ac_voltage_l3', 'ac_frequency', 'pcc_current_l1',
    'pcc_current_l2', 'pcc_current_l3', 'inverter_current_l1',
    'inverter_current_l2', 'inverter_current_l3',
)


def screenshot_geometry() -> dict:
    out = {}
    for key, shot in SCREENSHOTS.items():
        p = float(shot['emonio_active_w'])
        q = float(shot['emonio_reactive_var'])
        s = float(shot['emonio_apparent_va'])
        pcc_import = float(shot['sofar_pcc_import_w'])
        difference = pcc_import - p
        angle = math.degrees(math.atan2(difference, abs(q)))
        out[key] = {
            **shot,
            'difference_sofar_import_minus_emonio_active_w': rnd(difference, 4),
            'equivalent_phase_angle_deg_at_emonio_q': rnd(angle, 6),
            'q_times_tan_1deg_w': rnd(abs(q) * math.tan(math.radians(1.0)), 4),
            'hypot_p_q_va': rnd(math.hypot(p, q), 4),
            'reported_s_minus_hypot_p_q_va': rnd(s - math.hypot(p, q), 4),
            'calculated_pf_p_over_s': rnd(p / s, 6),
            'reported_pf': shot['emonio_pf'],
        }
    out['comparison'] = {
        'difference_2148_minus_2031_w': rnd(
            out['2148']['difference_sofar_import_minus_emonio_active_w'] -
            out['2031']['difference_sofar_import_minus_emonio_active_w'], 4),
        'emonio_active_change_2148_minus_2031_w': rnd(
            out['2148']['emonio_active_w'] - out['2031']['emonio_active_w'], 4),
        'emonio_reactive_magnitude_change_var': rnd(
            abs(out['2148']['emonio_reactive_var']) -
            abs(out['2031']['emonio_reactive_var']), 4),
        'sofar_pcc_import_change_w': rnd(
            out['2148']['sofar_pcc_import_w'] - out['2031']['sofar_pcc_import_w'], 4),
        'angle_change_deg': rnd(
            out['2148']['equivalent_phase_angle_deg_at_emonio_q'] -
            out['2031']['equivalent_phase_angle_deg_at_emonio_q'], 6),
        'interpretation': (
            'Both screenshots show nearly the same ~151 W SOFAR-minus-Emonio '
            'active discrepancy despite different Emonio P/Q and 10 W lower '
            'SOFAR PCC import. The arithmetic is consistent with a fixed ~1 '
            'degree phase/angle offset at ~8.4-8.7 kvar reactive current '
            '(or an equivalent CT/phase/boundary error); raw synchronized '
            'phase-resolved metering is required to separate those causes.'
        ),
    }
    return out


def audit_window(db_path: Path, start='2026-12-23T21:13:00+00:00') -> dict:
    if not db_path.exists():
        return {'available': False}
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    end = iso(datetime.now(timezone.utc))
    sessions = []
    for row in con.execute(
            'SELECT session_id, started_at, finished_at, status, '
            'physical_transmission FROM control_sessions WHERE device_id=? '
            'AND started_at>=? ORDER BY started_at', ('inverter_home', start)):
        sessions.append({
            'session_id': row['session_id'], 'started_at': row['started_at'],
            'finished_at': row['finished_at'], 'status': row['status'],
            'physical_transmission': row['physical_transmission'],
        })
    commands = []
    for row in con.execute(
            'SELECT recorded_at, session_id, command_type, payload_json, '
            'readback_json, transmission_result_json FROM physical_commands '
            'WHERE device_id=? AND recorded_at>=? ORDER BY recorded_at',
            ('inverter_home', start)):
        payload = json.loads(row['payload_json'] or '{}')
        readback = json.loads(row['readback_json'] or '{}')
        transmission = json.loads(row['transmission_result_json'] or '{}')
        commands.append({
            'recorded_at': row['recorded_at'], 'session_id': row['session_id'],
            'command_type': row['command_type'],
            'proposed_value': payload.get('proposed_value'),
            'readback_value': readback.get('decoded', readback.get('value')),
            'readback_raw_words': readback.get('raw_words'),
            'readback_match': readback.get('match'),
            'readback_observed_at': readback.get('observed_at'),
            'raw_request_hex': transmission.get('raw_request_hex'),
            'raw_response_hex': transmission.get('raw_response_hex'),
            'outcome': transmission.get('outcome'),
            'gateway_processing_ms': (transmission.get('timing') or {}).get(
                'gateway_processing_ms'),
        })
    con.close()
    return {'available': True, 'start_utc': start, 'end_utc': end,
            'sessions': sessions, 'physical_commands': commands}


def aux_timeline_summary(bundle: Path) -> dict:
    base = bundle / 'telemetry'
    snaps, blocks = {}, {}
    with gzip.open(base / 'auxiliary_snapshots.jsonl.gz', 'rt') as fh:
        for line in fh:
            row = json.loads(line); snaps[row['snapshot_id']] = row
    with gzip.open(base / 'auxiliary_blocks.jsonl.gz', 'rt') as fh:
        for line in fh:
            row = json.loads(line); blocks[row['block_id']] = row
    wanted = {'energy_storage_mode', 'passive_scheduling_block',
              'passive_timeout_group', 'battery_current_limits',
              'bms_alarms', 'fault_words_1_18_0405', 'fault_words_19_30'}
    rows = {k: [] for k in wanted}
    with gzip.open(base / 'auxiliary_values.jsonl.gz', 'rt') as fh:
        for line in fh:
            row = json.loads(line); blk = blocks.get(row['block_id'])
            if not blk or blk.get('parameter_id') not in wanted:
                continue
            snap = snaps.get(blk.get('snapshot_id'), {})
            t = snap.get('completed_at') or snap.get('started_at')
            if not t:
                continue
            try:
                val = json.loads(row['value_json'])
            except (TypeError, ValueError):
                val = row['value_json']
            if isinstance(val, dict) and 'fields' in val:
                val = {k: v.get('value') for k, v in val['fields'].items()}
            rows[blk['parameter_id']].append((t, val, blk.get('raw_words_json')))
    for values in rows.values():
        values.sort(key=lambda item: item[0])
    mode_changes, prev = [], object()
    for t, val, _ in rows['energy_storage_mode']:
        if val != prev:
            mode_changes.append({'time_utc': t, 'mode': val}); prev = val
    schedule_changes, prev = [], object()
    for t, val, raw in rows['passive_scheduling_block']:
        if val != prev:
            schedule_changes.append({'time_utc': t, 'value': val,
                                     'raw_words_json': raw}); prev = val
    return {
        'mode_values_observed': sorted({str(v) for _, v, _ in rows['energy_storage_mode']}),
        'mode_changes_since_2015': mode_changes,
        'schedule_changes_since_2015': schedule_changes,
        'timeout_latest': rows['passive_timeout_group'][-1] if rows['passive_timeout_group'] else None,
        'battery_current_limits_latest': rows['battery_current_limits'][-1] if rows['battery_current_limits'] else None,
        'bms_alarms_latest': rows['bms_alarms'][-1] if rows['bms_alarms'] else None,
        'fault_words_latest': {
            'fault_words_1_18_0405': rows['fault_words_1_18_0405'][-1] if rows['fault_words_1_18_0405'] else None,
            'fault_words_19_30': rows['fault_words_19_30'][-1] if rows['fault_words_19_30'] else None,
        },
    }


def transition_samples(telemetry, commands: list[dict]) -> list[dict]:
    bat = telemetry.maps.get('battery1_power', {})
    inv = telemetry.maps.get('inverter_active_power_total', {})
    pcc = telemetry.maps.get('pcc_active_power_total', {})
    times = sorted(bat)
    out = []
    for cmd in commands:
        prop = cmd.get('proposed_value')
        if not isinstance(prop, dict) or 'blo_w' not in prop:
            continue
        rb = parse_ts(cmd['readback_observed_at'] or cmd['recorded_at'])
        following = [t for t in times if t > rb]
        first = following[0] if following else None
        first_zero = next((t for t in following if bat.get(t) == 0.0), None)
        first_100 = next((t for t in following if bat.get(t) == 100.0), None)
        out.append({
            'recorded_at': cmd['recorded_at'],
            'session_id': cmd['session_id'],
            'proposed_value': prop,
            'readback_raw_words': cmd.get('readback_raw_words'),
            'readback_match': cmd.get('readback_match'),
            'readback_observed_at': cmd.get('readback_observed_at'),
            'first_sample_after_readback': {
                'time_utc': iso(first),
                'dt_s': rnd((first - rb).total_seconds(), 3),
                'battery_power_w': bat.get(first),
                'inverter_active_power_w': inv.get(first),
                'pcc_active_power_w': pcc.get(first),
            } if first else None,
            'first_zero_battery': {
                'time_utc': iso(first_zero),
                'dt_s': rnd((first_zero - rb).total_seconds(), 3),
                'battery_power_w': bat.get(first_zero),
            } if first_zero else None,
            'first_100w_battery': {
                'time_utc': iso(first_100),
                'dt_s': rnd((first_100 - rb).total_seconds(), 3),
                'battery_power_w': bat.get(first_100),
            } if first_100 else None,
        })
    return out


def compact_window(telemetry, start, end) -> dict:
    wm = window_metrics(telemetry, start, end)
    m = wm.get('metrics', {})
    return {
        'window': wm.get('window'), 'n_cycles': wm.get('n_cycles'),
        'metrics': {k: m[k] for k in COMPACT_NAMES if k in m},
        'derived': wm.get('derived'), 'phase_estimates': wm.get('phase_estimates'),
        'energy_wh': wm.get('energy_wh'),
    }


def emonio_available_snapshot(bundle: Path) -> dict:
    root = bundle / 'emonio-recording-snapshot'
    summaries = []
    for csv_path in sorted(root.rglob('measurements.csv')):
        rows = list(csv.DictReader(csv_path.open()))
        valid = [row for row in rows if row.get('quality') == 'VALID']
        session_path = csv_path.with_name('session.json')
        session = json.loads(session_path.read_text()) if session_path.exists() else {}
        summaries.append({
            'directory': str(csv_path.parent.relative_to(root)),
            'session_id': session.get('session_id'),
            'n_rows': len(rows), 'n_valid': len(valid),
            'first_record_utc': rows[0]['record_utc'] if rows else None,
            'last_record_utc': rows[-1]['record_utc'] if rows else None,
            'covers_2148z': bool(rows and parse_ts(rows[-1]['record_utc']) >= parse_ts('2026-12-23T21:48:00Z')),
        })
    return {
        'available': bool(summaries), 'snapshots': summaries,
        'note': ('Available Emonio recording still ends at 20:53:08 UTC and '
                 'does not cover the 21:48 operator screenshot; that screenshot '
                 'remains separate operator-supplied external evidence.')
        if summaries and not any(x['covers_2148z'] for x in summaries) else None,
    }


def three_case_comparison(evidence_root: Path, tel3) -> dict:
    cases = {}
    for label, bundle_name, start, end, schedule, activation in (
        ('2031_original', CASE1_BUNDLE, '2026-12-23T20:28:00+00:00',
         '2026-12-23T20:38:17+00:00', {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
         'prior hot-start sequence; Blo=250 at 20:27:13 followed by Blo160 then Blo100'),
        ('2115_direct_restore', CASE2_BUNDLE, '2026-12-23T21:15:15+00:00',
         '2026-12-23T21:17:15+00:00', {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
         'direct 0/0/0 -> -100/100/400 after 70.7 s zero idle; no new high-Blo'),
    ):
        tel = load_telemetry(evidence_root / bundle_name, 'inverter_home')
        cases[label] = {
            'bundle': bundle_name, 'schedule': schedule, 'activation': activation,
            'window': compact_window(tel, start, end) if tel else None,
        }
    cases['2148_direct_restore_bup300'] = {
        'bundle': DEFAULT_BUNDLE,
        'schedule': {'gdes_w': 0, 'blo_w': 100, 'bup_w': 300},
        'activation': 'direct 0/0/0 -> 0/100/300 after intermediate 5c1b and restore; no new high-Blo',
        'window': compact_window(tel3, CASE3_START, CASE3_END),
    }
    summary = {}
    for key, item in cases.items():
        wm = item.get('window') or {}
        m = wm.get('metrics', {})
        d = wm.get('derived', {})
        pe = wm.get('phase_estimates', {})
        summary[key] = {
            'schedule': item['schedule'], 'activation': item['activation'],
            'n_cycles': wm.get('n_cycles'), 'span_s': (wm.get('window') or {}).get('span_s'),
            'battery_power_w': m.get('battery1_power', {}).get('mean'),
            'battery_current_a': m.get('battery1_current', {}).get('mean'),
            'battery_voltage_v': m.get('battery1_voltage', {}).get('mean'),
            'inverter_active_w': m.get('inverter_active_power_total', {}).get('mean'),
            'pcc_active_raw_w': m.get('pcc_active_power_total', {}).get('mean'),
            'system_load_0x04af_w': m.get('active_power_load_system_reported', {}).get('mean'),
            'dc_bus_voltage_v': m.get('dc_bus_voltage', {}).get('mean'),
            'battery_vi_w': d.get('battery_vi_w'),
            'residual_p_w': d.get('residual_p_bat_plus_inv_minus_pv_w'),
            'estimated_reactive_magnitude_var': pe.get('estimated_reactive_magnitude_var'),
            'estimated_pf_total': pe.get('estimated_pf_total'),
            'energy_wh': wm.get('energy_wh'),
        }
    return {'cases': cases, 'summary': summary}


def analyze_bundle(bundle: Path, evidence_root: Path) -> dict:
    chronology = audit_window(bundle / 'audit' / 'control-audit.sqlite')
    aux = aux_timeline_summary(bundle)
    tel = load_telemetry(bundle, 'inverter_home')
    if tel is None:
        raise SystemExit(f'telemetry not found under {bundle}')
    transitions = transition_samples(tel, chronology.get('physical_commands', []))
    windows = {
        label: compact_window(tel, start, end)
        for label, (start, end) in WINDOWS.items()
    }
    first_zero_after_c45a = next(
        (x for x in transitions if x['proposed_value'] == {'gdes_w': 0, 'blo_w': 0, 'bup_w': 0}
         and x['recorded_at'] == '2026-12-23T21:45:54.087680+00:00'), None)
    new_apply = next(
        (x for x in transitions if x['recorded_at'] == '2026-12-23T21:48:27.950877+00:00'), None)
    intermediate_apply = next(
        (x for x in transitions if x['recorded_at'] == '2026-12-23T21:47:31.507914+00:00'), None)
    return {
        'contract': CONTRACT, 'read_only': True, 'physical_control': False,
        'generated_at': iso(datetime.now(timezone.utc)),
        'evidence': {
            'bundle': bundle.name,
            'manifest': verify_bundle_manifest(bundle),
            'emonio': emonio_available_snapshot(bundle),
        },
        'chronology': chronology,
        'auxiliary': aux,
        'transitions': transitions,
        'key_transitions': {
            'c45a_restore_zero': first_zero_after_c45a,
            'intermediate_5c1b_apply_0_100_400': intermediate_apply,
            'new_06634157_apply_0_100_300': new_apply,
        },
        'windows': windows,
        'screenshot_geometry': screenshot_geometry(),
        'three_reproduction_comparison': three_case_comparison(evidence_root, tel),
    }


def write_outputs(result: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'summary.json').write_text(
        json.dumps(result, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    with (out_dir / 'command_chronology.csv').open('w', newline='') as f:
        fields = ['recorded_at', 'session_id', 'command_type', 'proposed_gdes_w',
                  'proposed_blo_w', 'proposed_bup_w', 'readback_raw_words',
                  'readback_match', 'readback_observed_at', 'raw_request_hex',
                  'raw_response_hex', 'outcome', 'gateway_processing_ms']
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
        for cmd in result['chronology'].get('physical_commands', []):
            p = cmd.get('proposed_value') if isinstance(cmd.get('proposed_value'), dict) else {}
            w.writerow({**{k: cmd.get(k) for k in fields if k in cmd},
                        'proposed_gdes_w': p.get('gdes_w'),
                        'proposed_blo_w': p.get('blo_w'),
                        'proposed_bup_w': p.get('bup_w')})
    with (out_dir / 'three_case_comparison.csv').open('w', newline='') as f:
        fields = ['case', 'schedule', 'activation', 'n_cycles', 'span_s',
                  'battery_power_w', 'battery_current_a', 'battery_voltage_v',
                  'inverter_active_w', 'pcc_active_raw_w',
                  'system_load_0x04af_w', 'dc_bus_voltage_v', 'battery_vi_w',
                  'residual_p_w', 'estimated_reactive_magnitude_var',
                  'estimated_pf_total']
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
        for key, row in result['three_reproduction_comparison']['summary'].items():
            out = {'case': key}
            for k in fields:
                if k == 'case':
                    continue
                value = row.get(k)
                out[k] = json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value
            w.writerow(out)


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default=str(repo_root / '.private-evidence'))
    ap.add_argument('--bundle', default=DEFAULT_BUNDLE)
    ap.add_argument('--output-dir', default=None)
    args = ap.parse_args()
    root = Path(args.evidence_root)
    out_dir = Path(args.output_dir) if args.output_dir else (
        root / 'research-analysis-output' / 'ari-reproduction-2148-20261223')
    result = analyze_bundle(root / args.bundle, root)
    write_outputs(result, out_dir)
    geo = result['screenshot_geometry']
    print(json.dumps({
        'output_dir': str(out_dir),
        'new_apply_first_100w': result['key_transitions']['new_06634157_apply_0_100_300']['first_100w_battery'],
        'intermediate_first_100w': result['key_transitions']['intermediate_5c1b_apply_0_100_400']['first_100w_battery'],
        'screenshot_2148': {k: geo['2148'][k] for k in (
            'difference_sofar_import_minus_emonio_active_w',
            'equivalent_phase_angle_deg_at_emonio_q',
            'q_times_tan_1deg_w')},
        'screenshot_comparison': geo['comparison'],
        'emonio': result['evidence']['emonio'],
    }, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
