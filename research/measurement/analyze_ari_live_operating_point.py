#!/usr/bin/env python3
"""Read-only analysis of preserved ARI live operating-point evidence bundles.

Consumes one or more private evidence bundles produced with
preserve_production_window.py plus read-only control-audit/recovery/API
snapshots. Replays verified physical commands, reconstructs chronological
state intervals, detects sustained zero-PV / positive-battery /
negative-inverter / near-zero-PCC operating points, calculates transition
deltas and settling times, compares with the published Labor Phase C
reference, and writes sanitized JSON/CSV outputs to a private output dir.

No device, gateway, service, network or production database is contacted.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
VIENNA = ZoneInfo('Europe/Vienna')
DEVICE = 'inverter_home'

# Published Labor 2026-12-22 Self-use Phase C capacitor-only reference
# (docs/research/ari-labor-internal-power-regulation-dc-bus.md §9.19–§9.22).
LABOR_REFERENCE = {
    'label': 'Labor 2026-12-22 Self-use Phase C (capacitors only, 249 cycles)',
    'n': 249,
    'battery_power_w': 77.67,
    'battery_v_i_w': 80.36,
    'battery_current_a': 0.20,
    'inverter_active_power_total_w': -59.64,
    'inverter_l1_active_power_w': 25.06,
    'inverter_l2_active_power_w': -74.98,
    'inverter_l3_active_power_w': -9.52,
    'pcc_active_power_total_w': 0.56,
    'pcc_mean_current_a': 7.45,
    'load_active_power_total_w': 161.08,
    'load_l1_active_power_w': 110.0,
    'load_l2_active_power_w': 10.0,
    'load_l3_active_power_w': 41.08,
    'pv_power_w': 0.0,
    'dc_bus_voltage_v': 692.21,
    'residual_p_w': 18.03,
}

MEASUREMENT_MAP = {
    'battery_power_w': 'battery1_power',
    'battery_current_a': 'battery1_current',
    'battery_voltage_v': 'battery1_voltage',
    'battery_soc_pct': 'battery1_soc',
    'battery_temperature_c': 'battery1_temperature',
    'inverter_active_power_total_w': 'inverter_active_power_total',
    'inverter_l1_active_power_w': 'inverter_active_power_l1',
    'inverter_l2_active_power_w': 'inverter_active_power_l2',
    'inverter_l3_active_power_w': 'inverter_active_power_l3',
    'pcc_active_power_total_w': 'pcc_active_power_total',
    'pcc_l1_active_power_w': 'pcc_active_power_l1',
    'pcc_l2_active_power_w': 'pcc_active_power_l2',
    'pcc_l3_active_power_w': 'pcc_active_power_l3',
    'pcc_current_l1_a': 'pcc_current_l1',
    'pcc_current_l2_a': 'pcc_current_l2',
    'pcc_current_l3_a': 'pcc_current_l3',
    'inverter_current_l1_a': 'inverter_current_l1',
    'inverter_current_l2_a': 'inverter_current_l2',
    'inverter_current_l3_a': 'inverter_current_l3',
    'load_active_power_total_w': 'load_active_power_total',
    'load_l1_active_power_w': 'load_active_power_l1',
    'load_l2_active_power_w': 'load_active_power_l2',
    'load_l3_active_power_w': 'load_active_power_l3',
    'system_load_w': 'active_power_load_system_reported',
    'external_generation_w': 'active_power_external_generation_reported',
    'pv1_power_w': 'pv1_power',
    'pv2_power_w': 'pv2_power',
    'dc_bus_voltage_v': 'dc_bus_voltage',
    'inverter_operating_state': 'inverter_operating_state',
}

STATE_KEYS = (
    'energy_storage_mode', 'gdes_w', 'blo_w', 'bup_w',
    'power_control_flags', 'active_export_limit_raw',
    'active_import_limit_raw', 'reactive_power_setpoint_raw',
    'power_factor_setpoint_raw', 'feed_in_limitation_mode',
    'feed_in_power_limit_w', 'remote_on_off_control',
    'timeout_s', 'timeout_action', 'allowed_feed_in_w',
    'allowed_grid_import_w', 'unbalanced_support',
)

STATE_LABELS = {
    'energy_storage_mode': 'mode',
    'gdes_w': 'Gdes_W',
    'blo_w': 'Blo_W',
    'bup_w': 'Bup_W',
    'power_control_flags': 'QPF_flags',
    'active_export_limit_raw': 'export_limit_raw',
    'active_import_limit_raw': 'import_limit_raw',
    'reactive_power_setpoint_raw': 'Q_raw',
    'power_factor_setpoint_raw': 'PF_raw',
    'feed_in_limitation_mode': 'feed_in_mode',
    'feed_in_power_limit_w': 'feed_in_limit_W',
    'remote_on_off_control': 'remote_on_off',
    'timeout_s': 'timeout_s',
    'timeout_action': 'timeout_action',
    'allowed_feed_in_w': 'allowed_feed_in_W',
    'allowed_grid_import_w': 'allowed_grid_import_W',
    'unbalanced_support': 'unbalanced_support',
}


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)


def fmt_utc(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def fmt_local(t: datetime | None) -> str | None:
    return t.astimezone(VIENNA).isoformat() if t else None


def read_jsonl_gz(path: Path):
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        for line in f:
            yield json.loads(line)


def load_bundles(bundle_dirs: list[Path]) -> dict:
    cycles: dict[str, dict] = {}
    measurements: dict[int, dict] = {}
    blocks: dict[int, dict] = {}
    aux_snaps: dict[str, dict] = {}
    aux_blocks: dict[int, dict] = {}
    aux_values: dict[int, dict] = {}
    recovery: dict[str, dict] = {}
    api_controls: list[dict] = []
    audit_paths: list[tuple[datetime, Path]] = []
    inventories = []
    for b in sorted(bundle_dirs):
        tele = b / 'telemetry'
        if not (tele / 'cycles.jsonl.gz').is_file():
            continue
        inv = {'bundle': b.name, 'cycles': 0, 'measurements': 0, 'blocks': 0,
               'auxiliary_snapshots': 0, 'auxiliary_blocks': 0,
               'auxiliary_values': 0, 'has_audit': False}
        for r in read_jsonl_gz(tele / 'cycles.jsonl.gz'):
            if r.get('device_id') == DEVICE:
                cycles[r['cycle_id']] = r
                inv['cycles'] += 1
        for r in read_jsonl_gz(tele / 'measurements.jsonl.gz'):
            if r.get('device_id') == DEVICE:
                measurements[int(r['measurement_id'])] = r
                inv['measurements'] += 1
        for r in read_jsonl_gz(tele / 'blocks.jsonl.gz'):
            if r.get('device_id') == DEVICE:
                blocks[int(r['block_id'])] = r
                inv['blocks'] += 1
        for name, target in (('auxiliary_snapshots.jsonl.gz', aux_snaps),
                             ('auxiliary_blocks.jsonl.gz', aux_blocks),
                             ('auxiliary_values.jsonl.gz', aux_values)):
            p = tele / name
            if p.is_file():
                for r in read_jsonl_gz(p):
                    key = r.get('snapshot_id') or r.get('block_id') or r.get('value_id')
                    target[key] = r
                    inv[name.split('.')[0]] += 1
        rec_dir = b / 'recovery-snapshots'
        if rec_dir.is_dir():
            for p in sorted(rec_dir.glob('*.json')):
                try:
                    d = json.loads(p.read_text())
                    recovery[d.get('audit_session_id') or d.get('session_id') or p.stem] = d
                except (OSError, ValueError):
                    pass
        api_p = b / 'api' / 'control-ari.json'
        if api_p.is_file():
            try:
                api_controls.append({
                    'bundle': b.name,
                    'saved_at': json.loads((b / 'manifest.json').read_text()).get('created_at')
                    if (b / 'manifest.json').is_file() else None,
                    'control': json.loads(api_p.read_text()),
                })
            except (OSError, ValueError):
                pass
        audit_p = b / 'audit' / 'control-audit.sqlite'
        if audit_p.is_file():
            inv['has_audit'] = True
            mtime = datetime.fromtimestamp(audit_p.stat().st_mtime, UTC)
            audit_paths.append((mtime, audit_p))
        inventories.append(inv)
    latest_audit = max(audit_paths, key=lambda x: x[0])[1] if audit_paths else None
    return {
        'cycles': cycles, 'measurements': measurements, 'blocks': blocks,
        'aux_snaps': aux_snaps, 'aux_blocks': aux_blocks,
        'aux_values': aux_values, 'recovery': recovery,
        'api_controls': api_controls, 'audit_path': latest_audit,
        'inventories': inventories,
    }


def build_timeline(data: dict) -> tuple[list[dict], dict]:
    by_cycle: dict[str, dict] = defaultdict(dict)
    raw_by_cycle: dict[str, dict] = defaultdict(dict)
    times_by_cycle: dict[str, list[datetime]] = defaultdict(list)
    for r in data['measurements'].values():
        cid = r['cycle_id']
        if cid not in data['cycles']:
            continue
        name = r['name']
        by_cycle[cid][name] = r.get('value')
        raw_by_cycle[cid][name] = r.get('raw_words_json')
        if r.get('response_received_at'):
            times_by_cycle[cid].append(parse_ts(r['response_received_at']))
    cycle_time = {}
    for cid, c in data['cycles'].items():
        if c.get('completed_at'):
            cycle_time[cid] = parse_ts(c['completed_at'])
        else:
            cycle_time[cid] = parse_ts(c['started_at'])
    rows = []
    for cid, vals in by_cycle.items():
        if cid not in cycle_time:
            continue
        m = {}
        for out_name, src in MEASUREMENT_MAP.items():
            v = vals.get(src)
            m[out_name] = float(v) if isinstance(v, (int, float)) else None
        pv1, pv2 = m.get('pv1_power_w'), m.get('pv2_power_w')
        if pv1 is not None and pv2 is not None:
            m['pv_power_w'] = pv1 + pv2
            m['pv_available'] = True
        else:
            m['pv_power_w'] = None
            m['pv_available'] = False
        if m.get('battery_voltage_v') is not None and m.get('battery_current_a') is not None:
            m['battery_v_i_w'] = m['battery_voltage_v'] * m['battery_current_a']
        else:
            m['battery_v_i_w'] = None
        if m.get('battery_power_w') is not None and m.get('inverter_active_power_total_w') is not None:
            m['residual_p_w'] = (m['battery_power_w'] + m['inverter_active_power_total_w']
                                 - (m.get('pv_power_w') or 0.0))
        else:
            m['residual_p_w'] = None
        pcc_cur = [m.get(f'pcc_current_l{i}_a') for i in (1, 2, 3)]
        m['pcc_mean_current_a'] = (sum(pcc_cur) / 3.0
                                   if all(v is not None for v in pcc_cur) else None)
        inv_cur = [m.get(f'inverter_current_l{i}_a') for i in (1, 2, 3)]
        m['inverter_mean_current_a'] = (sum(inv_cur) / 3.0
                                        if all(v is not None for v in inv_cur) else None)
        rows.append({
            'time': cycle_time[cid], 'cycle_id': cid, 'values': m,
            'raw': dict(raw_by_cycle[cid]),
            'last_measurement_time': max(times_by_cycle[cid]) if times_by_cycle[cid] else None,
        })
    rows.sort(key=lambda r: r['time'])
    return rows, raw_by_cycle


def _signed_i32(words: list[int]) -> int:
    hi, lo = int(words[0]) & 0xFFFF, int(words[1]) & 0xFFFF
    u = ((hi << 16) | lo) & 0xFFFFFFFF
    return u - 0x100000000 if u >= 0x80000000 else u


def _decode_readback(command_type: str, readback: dict) -> dict:
    out = {}
    if not isinstance(readback, dict):
        return out
    val = readback.get('value')
    if val is None:
        val = readback.get('decoded')
    words = readback.get('raw_words') or readback.get('value')
    if command_type == 'operating_mode_transition':
        if isinstance(val, dict) and 'energy_storage_mode' in val:
            out['energy_storage_mode'] = int(val['energy_storage_mode'])
        elif isinstance(readback.get('raw_words'), list) and readback['raw_words']:
            out['energy_storage_mode'] = int(readback['raw_words'][0])
        elif isinstance(val, (int, float)):
            out['energy_storage_mode'] = int(val)
    elif command_type in ('combined_passive_target', 'passive_schedule'):
        if isinstance(val, dict) and all(k in val for k in ('gdes_w', 'blo_w', 'bup_w')):
            for k in ('gdes_w', 'blo_w', 'bup_w'):
                out[k] = float(val[k])
        elif isinstance(readback.get('raw_words'), list) and len(readback['raw_words']) >= 6:
            w = readback['raw_words']
            out['gdes_w'] = float(_signed_i32(w[0:2]))
            out['blo_w'] = float(_signed_i32(w[2:4]))
            out['bup_w'] = float(_signed_i32(w[4:6]))
    elif command_type == 'remote_power_block':
        keys = ('power_control_flags', 'active_export_limit_raw',
                'active_import_limit_raw', 'reactive_power_setpoint_raw',
                'power_factor_setpoint_raw')
        if isinstance(val, dict):
            for k in keys:
                if k in val and val[k] is not None:
                    out[k] = val[k]
        elif isinstance(readback.get('raw_words'), list):
            w = readback['raw_words']
            raw_map = dict(zip(keys, w))
            out.update(raw_map)
    elif command_type == 'feed_in_limit_block':
        if isinstance(val, dict):
            for k in ('feed_in_limitation_mode', 'feed_in_power_limit_w'):
                if k in val and val[k] is not None:
                    out[k] = val[k]
        elif isinstance(readback.get('raw_words'), list) and len(readback['raw_words']) >= 2:
            out['feed_in_limitation_mode'] = readback['raw_words'][0]
            out['feed_in_power_limit_w'] = readback['raw_words'][1]
    elif command_type in ('remote_on_off_control', 'remote_on_off'):
        if isinstance(val, (int, float)):
            out['remote_on_off_control'] = int(val)
        elif isinstance(readback.get('raw_words'), list) and readback['raw_words']:
            out['remote_on_off_control'] = int(readback['raw_words'][0])
    return out


def load_audit(db_path: Path | None) -> dict:
    if db_path is None:
        return {'sessions': [], 'commands': [], 'originals': {}, 'current_session_id': None,
                'baseline': {}, 'baseline_time': None, 'baseline_raw_words': {}}
    db = sqlite3.connect('file:' + str(db_path.resolve()) + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    sessions = [dict(r) for r in db.execute('select * from control_sessions order by started_at')]
    commands = []
    for row in db.execute('select * from physical_commands order by recorded_at, command_audit_id'):
        r = dict(row)
        def j(key):
            try:
                return json.loads(r.get(key) or '{}') if r.get(key) else {}
            except (TypeError, ValueError):
                return {}
        payload, validation = j('payload_json'), j('validation_result_json')
        transmission, readback = j('transmission_result_json'), j('readback_json')
        typ = str(r.get('command_type') or '').replace('prepare_', '')
        decoded = _decode_readback(typ, readback)
        commands.append({
            'command_audit_id': int(r['command_audit_id']),
            'session_id': r['session_id'],
            'device_id': r['device_id'],
            'recorded_at': parse_ts(r['recorded_at']),
            'recorded_at_raw': r['recorded_at'],
            'command_type': typ,
            'register_address': payload.get('register_address') or transmission.get('register_address'),
            'register_hex': payload.get('register_hex'),
            'function_code': payload.get('function_code') or transmission.get('function_code'),
            'raw_encoded_words': payload.get('raw_encoded_words') or transmission.get('words'),
            'payload_original_value': payload.get('original_value'),
            'payload_proposed_value': payload.get('proposed_value'),
            'raw_request_hex': transmission.get('raw_request_hex'),
            'raw_response_hex': transmission.get('raw_response_hex'),
            'physical_transmission': bool(r['physical_transmission']),
            'request_status': transmission.get('request_status'),
            'outcome': transmission.get('outcome'),
            'applied': transmission.get('applied'),
            'readback_match': readback.get('match'),
            'readback_decoded': decoded,
            'readback_value': readback.get('value') or readback.get('decoded'),
            'readback_raw_words': readback.get('raw_words'),
            'readback_raw': readback,
            'readback_observed_at': readback.get('observed_at'),
            'execution_classification': r.get('execution_classification'),
            'transmission_timing': transmission.get('timing'),
            'electrical_before': j('electrical_before_json') or None,
            'electrical_after': j('electrical_after_json') or None,
        })
    # Original snapshots from physical_audit_events (complete payload key scan).
    originals = {}
    for row in db.execute("select * from physical_audit_events where event_type='physical_session_original_snapshot_preserved' order by created_at, sequence"):
        try:
            ev = json.loads(row['payload_json'] or '{}')
        except (TypeError, ValueError):
            ev = {}
        originals[row['session_id']] = {
            'time': parse_ts(row['created_at']),
            'values': ev.get('original_values') or ev.get('current_values') or {},
            'raw_words': ev.get('original_raw_words') or {},
        }
    db.close()
    # Current/latest session.
    current = sessions[-1] if sessions else None
    return {'sessions': sessions, 'commands': commands, 'originals': originals,
            'current_session_id': current['session_id'] if current else None,
            'current_session': current}


def setup_state(data: dict, audit: dict) -> dict:
    """Select the latest recovery/current-session baseline and replay commands."""
    recovered = sorted(data['recovery'].values(),
                       key=lambda r: parse_ts(r.get('captured_at') or r.get('started_at') or '1970-01-01T00:00:00+00:00'))
    current = None
    if audit.get('current_session_id'):
        for rec in recovered:
            if rec.get('audit_session_id') == audit['current_session_id']:
                current = rec
    if current is None and recovered:
        current = recovered[-1]
    baseline = {}
    baseline_time = None
    baseline_raw = {}
    if current:
        baseline = dict(current.get('original_values') or {})
        baseline_time = parse_ts(current.get('captured_at') or current.get('started_at'))
        baseline_raw = dict(current.get('original_raw_words') or {})
    else:
        # fallback from API control snapshot original values
        for api in data.get('api_controls', []):
            sess = (api['control'].get('session') or {})
            ov = sess.get('original_values')
            if ov:
                baseline = dict(ov)
                baseline_raw = dict(sess.get('original_raw_words') or {})
                baseline_time = parse_ts(sess.get('started_at') or '1970-01-01T00:00:00+00:00')
                break
    # Normalize aliases.
    if 'remote_on_off' in baseline and 'remote_on_off_control' not in baseline:
        baseline['remote_on_off_control'] = baseline['remote_on_off']
    state = {k: baseline.get(k) for k in STATE_KEYS}
    # If baseline lacks timeout/feed etc, fill from latest control API parameters.
    for api in data.get('api_controls', []):
        sess = api['control'].get('session') or {}
        orig = sess.get('original_values') or {}
        for k in STATE_KEYS:
            if state.get(k) is None and orig.get(k) is not None:
                state[k] = orig[k]
    events = []
    state_by_command = {}
    if baseline_time is not None:
        cmds = [c for c in audit['commands']
                if c['recorded_at'] >= baseline_time and c['physical_transmission']
                and c.get('request_status') == 'success' and c.get('readback_match') is not False]
        cmds.sort(key=lambda c: (c['recorded_at'], c['command_audit_id']))
        for c in cmds:
            before = dict(state)
            for k, v in c['readback_decoded'].items():
                if k in state:
                    state[k] = v
                elif k == 'remote_on_off':
                    state['remote_on_off_control'] = v
            after = dict(state)
            c['state_before'] = before
            c['state_after'] = after
            c['changed_fields'] = {
                k: {'from': before.get(k), 'to': after.get(k)}
                for k in STATE_KEYS if before.get(k) != after.get(k)
            }
            events.append(c)
            state_by_command[c['command_audit_id']] = after
    return {'baseline': baseline, 'baseline_time': baseline_time,
            'baseline_raw_words': baseline_raw, 'events': events,
            'state_by_command': state_by_command, 'final_state': dict(state),
            'recovery_snapshot': current}


def state_at(setup: dict, t: datetime) -> tuple[dict, dict | None, int | None]:
    events = setup['events']
    idx = None
    for i, c in enumerate(events):
        if c['recorded_at'] <= t:
            idx = i
        else:
            break
    if idx is None:
        return dict(setup['baseline']), None, None
    return dict(events[idx]['state_after']), events[idx], idx


def stat(vals):
    xs = [float(v) for v in vals if isinstance(v, (int, float)) and math.isfinite(float(v))]
    if not xs:
        return None
    mean = statistics.mean(xs)
    sd = statistics.stdev(xs) if len(xs) > 1 else 0.0
    return {'n': len(xs), 'mean': round(mean, 4), 'median': round(statistics.median(xs), 4),
            'min': round(min(xs), 4), 'max': round(max(xs), 4), 'std': round(sd, 4)}


def summarize_rows(rows: list[dict], start: datetime | None = None,
                   end: datetime | None = None) -> dict:
    selected = []
    for r in rows:
        if start is not None and r['time'] < start:
            continue
        if end is not None and r['time'] > end:
            continue
        selected.append(r)
    metrics = {}
    for key in list(MEASUREMENT_MAP) + [
            'pv_power_w', 'battery_v_i_w', 'residual_p_w',
            'pcc_mean_current_a', 'inverter_mean_current_a']:
        s = stat(r['values'].get(key) for r in selected)
        if s is not None:
            metrics[key] = s
    phase_sum = []
    abs_phase_sum = []
    for r in selected:
        phases = [r['values'].get(f'inverter_l{i}_active_power_w') for i in (1, 2, 3)]
        if all(v is not None for v in phases):
            phase_sum.append(sum(phases))
            abs_phase_sum.append(sum(abs(v) for v in phases))
    if phase_sum:
        metrics['inverter_phase_sum_w'] = stat(phase_sum)
        metrics['inverter_phase_abs_sum_w'] = stat(abs_phase_sum)
    return {
        'n_cycles': len(selected),
        'start_utc': fmt_utc(selected[0]['time']) if selected else None,
        'end_utc': fmt_utc(selected[-1]['time']) if selected else None,
        'start_local': fmt_local(selected[0]['time']) if selected else None,
        'end_local': fmt_local(selected[-1]['time']) if selected else None,
        'duration_s': round((selected[-1]['time'] - selected[0]['time']).total_seconds(), 3)
        if len(selected) > 1 else 0.0,
        'metrics': metrics,
    }


def interval_stats(rows: list[dict], start: datetime, end: datetime) -> dict:
    s = summarize_rows(rows, start, end)
    return s


def detect_candidate_intervals(rows: list[dict], setup: dict,
                               pcc_strict_w: float, pcc_relaxed_w: float,
                               min_duration_s: float, max_gap_s: float) -> dict:
    def qualify(r, pcc_limit):
        v = r['values']
        pv = v.get('pv_power_w')
        bat = v.get('battery_power_w')
        inv = v.get('inverter_active_power_total_w')
        pcc = v.get('pcc_active_power_total_w')
        return (pv is not None and abs(pv) <= 0.1
                and bat is not None and bat > 0.0
                and inv is not None and inv < 0.0
                and pcc is not None and abs(pcc) <= pcc_limit)

    def runs(limit):
        out, cur = [], []
        prev = None
        for r in rows:
            if not qualify(r, limit):
                if cur:
                    out.append(cur)
                    cur = []
                prev = None
                continue
            if prev is not None and (r['time'] - prev).total_seconds() > max_gap_s:
                if cur:
                    out.append(cur)
                cur = []
            cur.append(r)
            prev = r['time']
        if cur:
            out.append(cur)
        intervals = []
        for run in out:
            dur = (run[-1]['time'] - run[0]['time']).total_seconds()
            if dur < min_duration_s or len(run) < 3:
                continue
            s = summarize_rows(run)
            mean_pcc = s['metrics'].get('pcc_active_power_total_w', {}).get('mean')
            intervals.append({
                'start_utc': fmt_utc(run[0]['time']),
                'end_utc': fmt_utc(run[-1]['time']),
                'start_local': fmt_local(run[0]['time']),
                'end_local': fmt_local(run[-1]['time']),
                'duration_s': round(dur, 3),
                'n_cycles': len(run),
                'pcc_limit_w': limit,
                'mean_pcc_w': mean_pcc,
                'stats': s,
            })
        return intervals

    strict = runs(pcc_strict_w)
    relaxed = runs(pcc_relaxed_w)
    # Attach state and preceding command sequence.
    for group in (strict, relaxed):
        for iv in group:
            t0 = parse_ts(iv['start_utc'])
            st, cmd, idx = state_at(setup, t0)
            iv['configuration'] = {k: st.get(k) for k in STATE_KEYS}
            iv['triggering_or_last_command'] = None if cmd is None else {
                'recorded_at_utc': fmt_utc(cmd['recorded_at']),
                'recorded_at_local': fmt_local(cmd['recorded_at']),
                'command_type': cmd['command_type'],
                'changed_fields': cmd['changed_fields'],
                'readback_raw_words': cmd['readback_raw_words'],
            }
            iv['preceding_commands'] = [
                {
                    'recorded_at_utc': fmt_utc(c['recorded_at']),
                    'recorded_at_local': fmt_local(c['recorded_at']),
                    'command_type': c['command_type'],
                    'changed_fields': c['changed_fields'],
                    'readback_raw_words': c['readback_raw_words'],
                }
                for c in setup['events'][: (idx + 1) if idx is not None else 0]
            ][-12:]
    return {'strict_pcc_le_10w': strict, 'relaxed_pcc_le_threshold': relaxed}


def state_intervals(rows: list[dict], setup: dict, data_end: datetime) -> list[dict]:
    events = setup['events']
    starts = []
    if rows and setup['baseline_time'] and rows[0]['time'] < setup['baseline_time']:
        starts.append((rows[0]['time'], None, 'pre_session_context'))
    session_start = setup['baseline_time'] or (rows[0]['time'] if rows else data_end)
    starts.append((session_start, None, 'session_baseline'))
    starts += [(c['recorded_at'], c, 'command') for c in events]
    out = []
    for i, (t, cmd, label) in enumerate(starts):
        if t is None:
            continue
        end = starts[i + 1][0] if i + 1 < len(starts) else data_end
        if end <= t:
            continue
        st = dict(setup['baseline']) if cmd is None else dict(cmd['state_after'])
        end_inclusive = end - timedelta(microseconds=1)
        s = interval_stats(rows, t, end_inclusive)
        # Settled sub-window: exclude 5 s after command for post-command states.
        settle_guard = 5.0 if cmd is not None else 0.0
        settled_start = t + timedelta(seconds=settle_guard)
        settled = interval_stats(rows, settled_start, end_inclusive) if settled_start < end else None
        out.append({
            'index': i,
            'interval_kind': label,
            'state_start_utc': fmt_utc(t),
            'state_start_local': fmt_local(t),
            'state_end_utc': fmt_utc(end),
            'state_end_local': fmt_local(end),
            'duration_s': round((end - t).total_seconds(), 3),
            'command': None if cmd is None else {
                'command_audit_id': cmd['command_audit_id'],
                'recorded_at_utc': fmt_utc(cmd['recorded_at']),
                'recorded_at_local': fmt_local(cmd['recorded_at']),
                'command_type': cmd['command_type'],
                'changed_fields': cmd['changed_fields'],
                'readback_raw_words': cmd['readback_raw_words'],
                'readback_decoded': cmd['readback_decoded'],
            },
            'configuration': {k: st.get(k) for k in STATE_KEYS},
            'whole_interval': s,
            'settled_after_5s': settled,
            'candidate_summary': {
                'pv_zero_fraction': fraction(rows, t, end,
                    lambda v: v.get('pv_power_w') is not None and abs(v['pv_power_w']) <= 0.1),
                'battery_positive_fraction': fraction(rows, t, end,
                    lambda v: v.get('battery_power_w') is not None and v['battery_power_w'] > 0),
                'inverter_negative_fraction': fraction(rows, t, end,
                    lambda v: v.get('inverter_active_power_total_w') is not None and v['inverter_active_power_total_w'] < 0),
                'pcc_abs_le_10w_fraction': fraction(rows, t, end,
                    lambda v: v.get('pcc_active_power_total_w') is not None and abs(v['pcc_active_power_total_w']) <= 10),
                'pcc_abs_le_20w_fraction': fraction(rows, t, end,
                    lambda v: v.get('pcc_active_power_total_w') is not None and abs(v['pcc_active_power_total_w']) <= 20),
            },
        })
    return out


def fraction(rows, start, end, pred):
    sel = [r for r in rows if start <= r['time'] <= end]
    if not sel:
        return None
    return round(sum(1 for r in sel if pred(r['values'])) / len(sel), 4)


def settling_analysis(rows: list[dict], cmd: dict, next_time: datetime | None,
                      tolerance_w: float = 20.0) -> dict:
    t0 = cmd['recorded_at']
    end = next_time or (rows[-1]['time'] if rows else t0)
    post = [r for r in rows if t0 <= r['time'] <= end]
    if not post:
        return {'settled': False, 'reason': 'no post-command cycles'}
    # Settled reference: last up to 15 cycles before next command / data end,
    # at least 5 s after the command when available.
    tail_start = max(t0 + timedelta(seconds=5), end - timedelta(seconds=15))
    tail = [r for r in rows if tail_start <= r['time'] <= end]
    if len(tail) < 3:
        tail = post[-min(len(post), 5):]
    ref = {}
    for key in ('battery_power_w', 'inverter_active_power_total_w',
                'pcc_active_power_total_w'):
        vals = [r['values'].get(key) for r in tail if r['values'].get(key) is not None]
        ref[key] = statistics.median(vals) if vals else None
    if any(v is None for v in ref.values()):
        return {'settled': False, 'reason': 'missing settled metrics', 'reference': ref}
    def within(r):
        v = r['values']
        for key, target in ref.items():
            x = v.get(key)
            if x is None or abs(x - target) > tolerance_w:
                return False
        return True
    consec = []
    settled_time = None
    for r in post:
        if within(r):
            consec.append(r)
            if len(consec) >= 3:
                settled_time = consec[0]['time']
                break
        else:
            consec = []
    return {
        'settled': settled_time is not None,
        'settling_time_s': round((settled_time - t0).total_seconds(), 3) if settled_time else None,
        'first_within_3cycles_utc': fmt_utc(settled_time),
        'reference_settled': {k: round(v, 3) for k, v in ref.items()},
        'tolerance_w': tolerance_w,
        'observed_duration_after_command_s': round((post[-1]['time'] - t0).total_seconds(), 3),
        'truncated_by_next_command': next_time is not None and settle_tail_truncated(post, next_time, settled_time),
    }


def settle_tail_truncated(post, next_time, settled_time):
    if settled_time is None:
        return True
    return (post[-1]['time'] - settled_time).total_seconds() < 1.0 and next_time is not None


def transition_analysis(rows: list[dict], setup: dict, tolerance_w: float) -> list[dict]:
    events = setup['events']
    out = []
    for i, cmd in enumerate(events):
        t = cmd['recorded_at']
        next_t = events[i + 1]['recorded_at'] if i + 1 < len(events) else None
        # Pre window: 15 s before command, not crossing previous command+2s guard.
        prev_t = events[i - 1]['recorded_at'] if i > 0 else (setup['baseline_time'] or t)
        pre_start = max(t - timedelta(seconds=15), prev_t + timedelta(seconds=2))
        pre = summarize_rows(rows, pre_start, t - timedelta(microseconds=1))
        end = next_t or (rows[-1]['time'] if rows else t)
        # Settled post window: max(t+8s, next command minus 5s) .. next command.
        post_start = t + timedelta(seconds=8)
        post_end = next_t - timedelta(seconds=1) if next_t and next_t - t > timedelta(seconds=10) else end
        post = summarize_rows(rows, post_start, post_end) if post_start < end else summarize_rows(rows, t, end - timedelta(microseconds=1))
        settle = settling_analysis(rows, cmd, next_t, tolerance_w)
        changed = cmd.get('changed_fields') or {}
        deltas = {}
        for key in ('battery_power_w', 'inverter_active_power_total_w',
                    'pcc_active_power_total_w', 'load_active_power_total_w',
                    'pv_power_w', 'dc_bus_voltage_v'):
            pre_m = pre['metrics'].get(key, {}).get('mean')
            post_m = post['metrics'].get(key, {}).get('mean')
            if pre_m is not None and post_m is not None:
                deltas[key] = round(post_m - pre_m, 3)
        input_deltas = {}
        for k, ch in changed.items():
            if isinstance(ch.get('from'), (int, float)) and isinstance(ch.get('to'), (int, float)):
                input_deltas[k] = round(float(ch['to']) - float(ch['from']), 3)
            else:
                input_deltas[k] = ch
        out.append({
            'command_audit_id': cmd['command_audit_id'],
            'command_type': cmd['command_type'],
            'recorded_at_utc': fmt_utc(t),
            'recorded_at_local': fmt_local(t),
            'register_address': cmd.get('register_address'),
            'register_hex': cmd.get('register_hex'),
            'raw_encoded_words': cmd.get('raw_encoded_words'),
            'readback_raw_words': cmd.get('readback_raw_words'),
            'readback_decoded': cmd.get('readback_decoded'),
            'readback_match': cmd.get('readback_match'),
            'changed_fields': changed,
            'input_deltas': input_deltas,
            'pre_stats': pre,
            'post_settled_stats': post,
            'output_deltas': deltas,
            'settling': settle,
            'duration_until_next_command_s': round((end - t).total_seconds(), 3),
            'state_after': {k: cmd['state_after'].get(k) for k in STATE_KEYS},
        })
    return out


def gdes_sensitivity(transitions: list[dict], setup: dict) -> dict:
    independent = []
    for tr in transitions:
        changed = tr['changed_fields']
        if list(changed.keys()) == ['gdes_w']:
            dg = changed['gdes_w']['to'] - changed['gdes_w']['from']
            if dg:
                prior_blo_max = max([c['state_after'].get('blo_w') or 0
                                     for c in setup['events']
                                     if c['recorded_at'] < parse_ts(tr['recorded_at_utc']) and
                                     c['command_type'] == 'combined_passive_target'] or [0])
                post_high_blo_trigger = prior_blo_max >= 300
                item = {
                    'recorded_at_utc': tr['recorded_at_utc'],
                    'recorded_at_local': tr['recorded_at_local'],
                    'gdes_from_w': changed['gdes_w']['from'],
                    'gdes_to_w': changed['gdes_w']['to'],
                    'delta_gdes_w': dg,
                    'fixed_blo_w': tr['state_after'].get('blo_w'),
                    'fixed_bup_w': tr['state_after'].get('bup_w'),
                    'prior_max_blo_w': prior_blo_max,
                    'post_high_blo_trigger': post_high_blo_trigger,
                    'delta_battery_w': tr['output_deltas'].get('battery_power_w'),
                    'delta_inverter_w': tr['output_deltas'].get('inverter_active_power_total_w'),
                    'delta_pcc_w': tr['output_deltas'].get('pcc_active_power_total_w'),
                    'settling_time_s': tr['settling'].get('settling_time_s'),
                }
                for out_key, src in (('battery', 'delta_battery_w'),
                                     ('inverter', 'delta_inverter_w'),
                                     ('pcc', 'delta_pcc_w')):
                    val = item.get(src)
                    item[f'slope_{out_key}_per_gdes'] = (round(val / dg, 6)
                                                         if val is not None else None)
                independent.append(item)
    post = [x for x in independent if x['post_high_blo_trigger']]
    pre = [x for x in independent if not x['post_high_blo_trigger']]
    return {
        'independent_gdes_transitions': independent,
        'pre_high_blo_trigger': pre,
        'post_high_blo_trigger': post,
        'post_high_blo_trigger_count': len(post),
        'note': ('Slopes are descriptive single-step differences from sequential '
                 'uncontrolled operator experiments; they establish observed '
                 'sensitivity/correlation in the encountered state, not calibrated '
                 'causality or a unique hidden-state proof without independent metering '
                 'and repeated matched transitions.'),
    }


def labor_comparison(stats: dict | None) -> dict:
    if not stats:
        return None
    m = stats.get('metrics', {})
    out = {'reference': LABOR_REFERENCE, 'differences_ari_minus_labor': {}}
    mapping = {
        'battery_power_w': 'battery_power_w',
        'battery_v_i_w': 'battery_v_i_w',
        'battery_current_a': 'battery_current_a',
        'inverter_active_power_total_w': 'inverter_active_power_total_w',
        'inverter_l1_active_power_w': 'inverter_l1_active_power_w',
        'inverter_l2_active_power_w': 'inverter_l2_active_power_w',
        'inverter_l3_active_power_w': 'inverter_l3_active_power_w',
        'pcc_active_power_total_w': 'pcc_active_power_total_w',
        'pcc_mean_current_a': 'pcc_mean_current_a',
        'load_active_power_total_w': 'load_active_power_total_w',
        'load_l1_active_power_w': 'load_l1_active_power_w',
        'load_l2_active_power_w': 'load_l2_active_power_w',
        'load_l3_active_power_w': 'load_l3_active_power_w',
        'pv_power_w': 'pv_power_w',
        'dc_bus_voltage_v': 'dc_bus_voltage_v',
        'residual_p_w': 'residual_p_w',
    }
    ari_values = {}
    for k, lk in mapping.items():
        val = m.get(k, {}).get('mean')
        ari_values[k] = val
        if val is not None and lk in LABOR_REFERENCE:
            out['differences_ari_minus_labor'][k] = round(val - LABOR_REFERENCE[lk], 3)
    out['ari_values'] = ari_values
    return out


def preview_api_profiles(data: dict) -> dict:
    # Control API files captured in evidence only; no network/API contact here.
    out = []
    for api in data.get('api_controls', []):
        c = api['control']
        params = []
        for p in c.get('parameters') or []:
            if isinstance(p, dict):
                params.append({
                    'label': p.get('label'),
                    'field': p.get('field') or p.get('parameter_id') or p.get('id'),
                    'value': p.get('current_value') if 'current_value' in p else p.get('value'),
                    'unit': p.get('unit'),
                })
        out.append({
            'bundle': api.get('bundle'),
            'saved_at': api.get('saved_at'),
            'control_enabled': c.get('control_enabled'),
            'control_allowed': c.get('control_allowed'),
            'session_active': c.get('session_active'),
            'physical_control_locked': c.get('physical_control_locked'),
            'parameters': params,
        })
    return {'api_control_snapshots': out}


def settings_snapshot(baseline: dict, raw_words: dict) -> dict:
    return {
        'values': {STATE_LABELS.get(k, k): baseline.get(k) for k in STATE_KEYS},
        'raw_words': raw_words,
    }


def build_summary(bundle_dirs: list[Path], args) -> dict:
    data = load_bundles(bundle_dirs)
    rows, _raw = build_timeline(data)
    audit = load_audit(data['audit_path'])
    setup = setup_state(data, audit)
    data_end = rows[-1]['time'] if rows else datetime.now(UTC)
    states = state_intervals(rows, setup, data_end)
    candidates = detect_candidate_intervals(
        rows, setup, args.pcc_strict_w, args.pcc_relaxed_w,
        args.min_sustained_s, args.max_gap_s)
    transitions = transition_analysis(rows, setup, args.settle_tolerance_w)
    gdes = gdes_sensitivity(transitions, setup)
    strict = candidates['strict_pcc_le_10w']
    relaxed = candidates['relaxed_pcc_le_threshold']
    # Choose strongest/longest candidate for Labor comparison.
    best = max((strict or relaxed), key=lambda x: x['duration_s'], default=None)
    comparison_best = labor_comparison(best['stats'] if best else None)
    comparison_final = labor_comparison(states[-1]['settled_after_5s'] if states else None)
    latest_state = states[-1] if states else None
    tail_start = data_end - timedelta(seconds=60)
    latest_tail_60s = summarize_rows(rows, tail_start, data_end)
    # Per-cycle criterion counts (even transient cycles, before sustained-run filter).
    cycle_conditions = {
        'total_cycles_with_pv_and_power_metrics': 0,
        'pv_zero': 0,
        'battery_positive': 0,
        'inverter_negative': 0,
        'pcc_abs_le_10w': 0,
        'pcc_abs_le_20w': 0,
        'pv_zero_and_battery_positive_and_inverter_negative': 0,
        'all_four_strict_pcc_le_10w': 0,
        'all_four_relaxed_pcc_le_20w': 0,
    }
    transient_matches = []
    transient_strict_matches = []
    for r in rows:
        v = r['values']
        pv, bat = v.get('pv_power_w'), v.get('battery_power_w')
        inv, pcc = v.get('inverter_active_power_total_w'), v.get('pcc_active_power_total_w')
        if None in (pv, bat, inv, pcc):
            continue
        cycle_conditions['total_cycles_with_pv_and_power_metrics'] += 1
        z = abs(pv) <= 0.1
        bp = bat > 0.0
        ineg = inv < 0.0
        s10 = abs(pcc) <= args.pcc_strict_w
        s20 = abs(pcc) <= args.pcc_relaxed_w
        cycle_conditions['pv_zero'] += int(z)
        cycle_conditions['battery_positive'] += int(bp)
        cycle_conditions['inverter_negative'] += int(ineg)
        cycle_conditions['pcc_abs_le_10w'] += int(s10)
        cycle_conditions['pcc_abs_le_20w'] += int(s20)
        cycle_conditions['pv_zero_and_battery_positive_and_inverter_negative'] += int(z and bp and ineg)
        cycle_conditions['all_four_strict_pcc_le_10w'] += int(z and bp and ineg and s10)
        cycle_conditions['all_four_relaxed_pcc_le_20w'] += int(z and bp and ineg and s20)
        if z and bp and ineg and s20:
            st, cmd, _idx = state_at(setup, r['time'])
            match = {
                'time_utc': fmt_utc(r['time']),
                'time_local': fmt_local(r['time']),
                'cycle_id': r['cycle_id'],
                'battery_power_w': bat,
                'inverter_active_power_total_w': inv,
                'pcc_active_power_total_w': pcc,
                'pv_power_w': pv,
                'load_active_power_total_w': v.get('load_active_power_total_w'),
                'configuration': {k: st.get(k) for k in STATE_KEYS},
                'last_command_utc': fmt_utc(cmd['recorded_at']) if cmd else None,
                'raw_words': r.get('raw'),
            }
            transient_matches.append(match)
            if s10:
                transient_strict_matches.append(match)
    # Key operating-point candidates that are positive-charge / negative-inverter
    # with zero PV even if PCC is not near zero: kept as non-candidates.
    other_intervals = []
    for st in states:
        s = st.get('settled_after_5s') or st.get('whole_interval')
        m = (s or {}).get('metrics', {})
        bat = m.get('battery_power_w', {}).get('mean')
        inv = m.get('inverter_active_power_total_w', {}).get('mean')
        pcc = m.get('pcc_active_power_total_w', {}).get('mean')
        pv = m.get('pv_power_w', {}).get('mean')
        if bat is not None and bat > 0 and inv is not None and inv < 0:
            other_intervals.append({
                'state_start_utc': st['state_start_utc'],
                'state_end_utc': st['state_end_utc'],
                'duration_s': st['duration_s'],
                'n_cycles': (s or {}).get('n_cycles'),
                'battery_w': bat, 'inverter_w': inv, 'pcc_w': pcc,
                'pv_w': pv,
                'load_w': m.get('load_active_power_total_w', {}).get('mean'),
                'configuration': st['configuration'],
                'is_near_zero_pcc_candidate': (pcc is not None and abs(pcc) <= args.pcc_strict_w
                                               and pv is not None and abs(pv) <= 0.1),
            })
    # Reproducibility packet.
    final_cmd = setup['events'][-1] if setup['events'] else None
    reproducibility = {
        'initial_configuration_at_session_original_snapshot': settings_snapshot(
            setup['baseline'], setup['baseline_raw_words']),
        'originating_session_id': (setup['recovery_snapshot'] or {}).get('audit_session_id'),
        'session_started_utc': fmt_utc(setup['baseline_time']),
        'session_started_local': fmt_local(setup['baseline_time']),
        'chronological_commands': [
            {
                'index': i + 1,
                'recorded_at_utc': fmt_utc(c['recorded_at']),
                'recorded_at_local': fmt_local(c['recorded_at']),
                'command_type': c['command_type'],
                'register_address': c.get('register_address'),
                'register_hex': c.get('register_hex'),
                'raw_encoded_words': c.get('raw_encoded_words'),
                'readback_raw_words': c.get('readback_raw_words'),
                'readback_decoded': c.get('readback_decoded'),
                'readback_match': c.get('readback_match'),
                'changed_fields': c['changed_fields'],
            }
            for i, c in enumerate(setup['events'])
        ],
        'verified_final_state': settings_snapshot(setup['final_state'], {}),
        'last_command_utc': fmt_utc(final_cmd['recorded_at']) if final_cmd else None,
        'observed_data_window_utc': {
            'start': fmt_utc(rows[0]['time']) if rows else None,
            'end': fmt_utc(rows[-1]['time']) if rows else None,
        },
        'required_preceding_conditions': {
            'physical': ('Operator-reported ARI configuration: V120005, experimental DC '
                         'input disconnected, only delta capacitors connected to LOAD, '
                         'no additional LOAD consumers (not independently metered here).'),
            'electrical': 'Zero reported PV/DC input; grid-connected operating state 2.',
            'control': ('Passive mode 3 with verified schedule readback; any high-Blo '
                        'preceding trigger sequence is listed chronologically above.'),
        },
        'limitations': [
            'All values are inverter-reported telemetry (10 W active-power quantization); no synchronized independent calibrated AC/PCC or DC battery meter is included.',
            'Sequential uncontrolled operator transitions provide observed state-specific correlation/sensitivity, not calibrated causality or proof of a unique hidden controller state.',
            'Missing samples are preserved; no interpolation or fabricated values.',
            'Operator configuration (capacitors/DC disconnect/loads) is reported context, not independently measured by SOFAR telemetry.',
        ],
    }
    state_labor_comparisons = []
    for st in states:
        stats = st.get('settled_after_5s') or st.get('whole_interval')
        comp = labor_comparison(stats)
        state_labor_comparisons.append({
            'interval_kind': st.get('interval_kind'),
            'state_start_utc': st['state_start_utc'],
            'state_end_utc': st['state_end_utc'],
            'duration_s': st['duration_s'],
            'configuration': st['configuration'],
            'ari_values': comp.get('ari_values') if comp else None,
            'differences_ari_minus_labor': comp.get('differences_ari_minus_labor') if comp else None,
        })
    return {
        'contract': 'ari_live_operating_point_analysis_v1',
        'generated_at_utc': fmt_utc(datetime.now(UTC)),
        'device_id': DEVICE,
        'evidence_inventory': data['inventories'],
        'data_window': {
            'start_utc': fmt_utc(rows[0]['time']) if rows else None,
            'end_utc': fmt_utc(rows[-1]['time']) if rows else None,
            'start_local': fmt_local(rows[0]['time']) if rows else None,
            'end_local': fmt_local(rows[-1]['time']) if rows else None,
            'n_cycles': len(rows),
            'communication_outcomes': dict(Counter(c.get('communication_outcome') for c in data['cycles'].values())),
        },
        'candidate_criteria': {
            'pv_abs_le_w': 0.1,
            'battery_power_gt_w': 0.0,
            'inverter_active_power_lt_w': 0.0,
            'pcc_strict_abs_le_w': args.pcc_strict_w,
            'pcc_relaxed_abs_le_w': args.pcc_relaxed_w,
            'min_duration_s': args.min_sustained_s,
            'max_gap_s': args.max_gap_s,
        },
        'candidate_intervals': {
            'strict_pcc_le_10w': strict,
            'relaxed_pcc_le_threshold': relaxed,
        },
        'per_cycle_criterion_counts': cycle_conditions,
        'transient_cycle_matches_relaxed_pcc_le_threshold': transient_matches,
        'transient_cycle_matches_strict_pcc_le_10w': transient_strict_matches,
        'best_candidate': best,
        'labor_comparison_best_candidate': comparison_best,
        'labor_comparison_latest_settled_state': comparison_final,
        'labor_comparison_latest_tail_60s': labor_comparison(latest_tail_60s),
        'latest_tail_60s_stats': latest_tail_60s,
        'state_interval_labor_comparisons': state_labor_comparisons,
        'closest_positive_charge_negative_inverter_intervals': sorted(
            other_intervals,
            key=lambda x: abs(x.get('pcc_w') if x.get('pcc_w') is not None else 1e9)),
        'positive_charge_negative_inverter_state_intervals_including_non_candidates': other_intervals,
        'state_intervals': states,
        'command_transitions': transitions,
        'gdes_sensitivity': gdes,
        'reproducibility': reproducibility,
        'api_snapshots': preview_api_profiles(data),
        'audit_summary': {
            'current_session_id': audit.get('current_session_id'),
            'current_session': audit.get('current_session'),
            'session_count': len(audit.get('sessions') or []),
            'physical_command_count_in_replayed_session': len(setup['events']),
            'all_commands_preview': [
                {
                    'command_audit_id': c['command_audit_id'],
                    'session_id': c['session_id'],
                    'recorded_at_utc': fmt_utc(c['recorded_at']),
                    'command_type': c['command_type'],
                    'physical_transmission': c['physical_transmission'],
                    'request_status': c['request_status'],
                    'readback_match': c['readback_match'],
                    'readback_decoded': c['readback_decoded'],
                    'readback_raw_words': c['readback_raw_words'],
                }
                for c in audit['commands'][-25:]
            ],
        },
    }


def write_outputs(summary: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (out_dir / 'summary.json').write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + '\n')
    # Timeline CSV: one row per chronological command plus final state.
    rows = []
    for tr in summary['command_transitions']:
        pre = tr['pre_stats']['metrics'] if tr['pre_stats'] else {}
        post = tr['post_settled_stats']['metrics'] if tr['post_settled_stats'] else {}
        def m(d, k):
            return d.get(k, {}).get('mean')
        rows.append({
            'time_utc': tr['recorded_at_utc'],
            'time_vienna': tr['recorded_at_local'],
            'event': tr['command_type'],
            'verified_fields': json.dumps(tr['changed_fields'], sort_keys=True),
            'readback_raw_words': json.dumps(tr['readback_raw_words']),
            'pre_battery_w': m(pre, 'battery_power_w'),
            'post_battery_w': m(post, 'battery_power_w'),
            'pre_battery_current_a': m(pre, 'battery_current_a'),
            'post_battery_current_a': m(post, 'battery_current_a'),
            'pre_inverter_total_w': m(pre, 'inverter_active_power_total_w'),
            'post_inverter_total_w': m(post, 'inverter_active_power_total_w'),
            'post_inverter_l1_w': m(post, 'inverter_l1_active_power_w'),
            'post_inverter_l2_w': m(post, 'inverter_l2_active_power_w'),
            'post_inverter_l3_w': m(post, 'inverter_l3_active_power_w'),
            'pre_pcc_total_w': m(pre, 'pcc_active_power_total_w'),
            'post_pcc_total_w': m(post, 'pcc_active_power_total_w'),
            'post_pcc_l1_w': m(post, 'pcc_l1_active_power_w'),
            'post_pcc_l2_w': m(post, 'pcc_l2_active_power_w'),
            'post_pcc_l3_w': m(post, 'pcc_l3_active_power_w'),
            'pre_load_total_w': m(pre, 'load_active_power_total_w'),
            'post_load_total_w': m(post, 'load_active_power_total_w'),
            'post_load_l1_w': m(post, 'load_l1_active_power_w'),
            'post_load_l2_w': m(post, 'load_l2_active_power_w'),
            'post_load_l3_w': m(post, 'load_l3_active_power_w'),
            'pre_pv_w': m(pre, 'pv_power_w'),
            'post_pv_w': m(post, 'pv_power_w'),
            'pre_dc_bus_v': m(pre, 'dc_bus_voltage_v'),
            'post_dc_bus_v': m(post, 'dc_bus_voltage_v'),
            'settling_time_s': tr['settling'].get('settling_time_s'),
            'duration_until_next_command_s': tr['duration_until_next_command_s'],
        })
    if rows:
        with (out_dir / 'timeline.csv').open('w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    # State intervals CSV.
    state_rows = []
    for st in summary['state_intervals']:
        s = st.get('settled_after_5s') or st.get('whole_interval')
        m = (s or {}).get('metrics', {})
        state_rows.append({
            'state_start_utc': st['state_start_utc'],
            'state_end_utc': st['state_end_utc'],
            'duration_s': st['duration_s'],
            'n_cycles': (s or {}).get('n_cycles'),
            'mode': st['configuration'].get('energy_storage_mode'),
            'gdes_w': st['configuration'].get('gdes_w'),
            'blo_w': st['configuration'].get('blo_w'),
            'bup_w': st['configuration'].get('bup_w'),
            'battery_w': m.get('battery_power_w', {}).get('mean'),
            'inverter_total_w': m.get('inverter_active_power_total_w', {}).get('mean'),
            'pcc_total_w': m.get('pcc_active_power_total_w', {}).get('mean'),
            'load_total_w': m.get('load_active_power_total_w', {}).get('mean'),
            'pv_w': m.get('pv_power_w', {}).get('mean'),
            'dc_bus_v': m.get('dc_bus_voltage_v', {}).get('mean'),
            'pv_zero_fraction': st['candidate_summary'].get('pv_zero_fraction'),
            'battery_positive_fraction': st['candidate_summary'].get('battery_positive_fraction'),
            'inverter_negative_fraction': st['candidate_summary'].get('inverter_negative_fraction'),
            'pcc_abs_le_10w_fraction': st['candidate_summary'].get('pcc_abs_le_10w_fraction'),
        })
    if state_rows:
        with (out_dir / 'state_intervals.csv').open('w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(state_rows[0].keys()))
            w.writeheader()
            w.writerows(state_rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default='.private-evidence')
    ap.add_argument('--bundle-dir', action='append', default=[],
                    help='Explicit evidence bundle directory (repeatable). If omitted, auto-discovers ari-live-operating-point-* bundles.')
    ap.add_argument('--output-dir', default=None)
    ap.add_argument('--pcc-strict-w', type=float, default=10.0)
    ap.add_argument('--pcc-relaxed-w', type=float, default=20.0)
    ap.add_argument('--min-sustained-s', type=float, default=10.0)
    ap.add_argument('--max-gap-s', type=float, default=3.0)
    ap.add_argument('--settle-tolerance-w', type=float, default=20.0)
    args = ap.parse_args()
    root = Path(args.evidence_root)
    if args.bundle_dir:
        bundle_dirs = [Path(p) for p in args.bundle_dir]
    else:
        bundle_dirs = sorted(p for p in root.glob('ari-live-operating-point-*')
                             if (p / 'telemetry' / 'cycles.jsonl.gz').is_file())
    if not bundle_dirs:
        raise SystemExit('No evidence bundle found')
    summary = build_summary(bundle_dirs, args)
    out_dir = Path(args.output_dir) if args.output_dir else (root / 'research-analysis-output' / 'ari-live-operating-point')
    write_outputs(summary, out_dir)
    print(json.dumps({
        'out_dir': str(out_dir),
        'bundles': [b.name for b in bundle_dirs],
        'cycles': summary['data_window']['n_cycles'],
        'data_window_utc': [summary['data_window']['start_utc'], summary['data_window']['end_utc']],
        'strict_candidates': len(summary['candidate_intervals']['strict_pcc_le_10w']),
        'relaxed_candidates': len(summary['candidate_intervals']['relaxed_pcc_le_threshold']),
        'state_intervals': len(summary['state_intervals']),
        'commands_replayed': summary['reproducibility']['chronological_commands'].__len__(),
    }, indent=2))


if __name__ == '__main__':
    main()
