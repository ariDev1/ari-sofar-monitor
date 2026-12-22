#!/usr/bin/env python3
"""Read-only reconstruction of the 2026-12-22 physical 100 W charging preset.

Consumes only preserved private evidence bundles and the preserved audit
snapshot.  It reconstructs the actual four-stage Preset execution, timing,
register readbacks, telemetry trajectories, settled operating points, path
comparison against the historical 2026-12-22 manual and supplemental sessions
and the 2026-12-19 high-Blo evidence, full phase/current/PF/residual metrics,
and auxiliary BMS/fault/DC-bus diagnostics.  Published Labor Phase C values are
included as the fixed reference documented in
docs/research/labor-selfuse-rc-load-experiment-20261222.md.

No device, gateway, production database, service or network is contacted.
Missing values are preserved as missing; no interpolation or fabricated values
are inserted.  Raw private rows remain outside Git.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import hashlib
import json
import math
import sqlite3
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
DEVICE = 'inverter_home'

DEFAULT_PRESET_BUNDLE = '.private-evidence/ari-preset-physical-execution-20261222T153458Z'
DEFAULT_SUPPLEMENTAL_BUNDLE = (
    '.private-evidence/ari-supplemental-window-20261222T150000Z-151600Z-20261222T153631Z')
DEFAULT_ORIGINAL_BUNDLES = [
    '.private-evidence/ari-live-operating-point-20261222T145520Z',
    '.private-evidence/ari-live-operating-point-20261222T150530Z-followup',
]
DEFAULT_DEC19_SNAPSHOTS = [
    '.private-evidence/experiment-20261219T102453Z-production-snapshot',
    '.private-evidence/experiment-20261219T144857Z-state-dependent-passive',
]

PRESET_SESSION_ID = 'aa28b882-726b-46e9-96d9-94e112ffef35'
SUPPLEMENTAL_SESSIONS = {
    '054ff3bb': '054ff3bb-7983-4d2e-a41a-d066a7102ade',
    '6bc55b5a': '6bc55b5a-b844-49c3-a46d-c77da4b1246d',
}
ORIGINAL_SESSION_ID = 'cc33d297-f367-4ee2-92a7-1823ba60627e'

# Historical settled references used only for a uniform transition-timing
# detection.  They are the published §9.23 values, not new measurements.
SETTLED_REFS = {
    'activate_350w': {
        'battery1_power': 350.0,
        'inverter_active_power_total': -327.5,
        'pcc_active_power_total': -399.4,
    },
    'intermediate_150w': {
        'battery1_power': 150.0,
        'inverter_active_power_total': -129.2,
        'pcc_active_power_total': -201.8,
    },
    'final_100w': {
        'battery1_power': 100.0,
        'inverter_active_power_total': -82.57,
        'pcc_active_power_total': -153.23,
    },
}

STAGE_SPECS = {
    'passive_mode': {
        'label': 'Enter Passive mode (3)',
        'register_hex': '0x1110',
        'raw_words': [3],
        'target': {'energy_storage_mode': 3},
    },
    'activate_350w': {
        'label': 'Activate charging: Gdes -100 W, Blo 350 W, Bup 400 W',
        'register_hex': '0x1187',
        'raw_words': [65535, 65436, 0, 350, 0, 400],
        'target': {'gdes_w': -100, 'blo_w': 350, 'bup_w': 400},
    },
    'intermediate_150w': {
        'label': 'Intermediate step: Gdes -100 W, Blo 150 W, Bup 400 W',
        'register_hex': '0x1187',
        'raw_words': [65535, 65436, 0, 150, 0, 400],
        'target': {'gdes_w': -100, 'blo_w': 150, 'bup_w': 400},
    },
    'final_100w': {
        'label': 'Final step: Gdes -100 W, Blo 100 W, Bup 400 W',
        'register_hex': '0x1187',
        'raw_words': [65535, 65436, 0, 100, 0, 400],
        'target': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
    },
}

DEFAULT_STATE = {
    'energy_storage_mode': 0,
    'gdes_w': 0, 'blo_w': 0, 'bup_w': 0,
    'power_control_flags': 0,
    'active_export_limit_raw': 1000,
    'active_import_limit_raw': 1000,
    'reactive_power_setpoint_raw': 0,
    'power_factor_setpoint_raw': 100,
    'feed_in_limitation_mode': 0,
    'feed_in_power_limit_w': 0,
    'remote_on_off': 1,
    'timeout_s': 0, 'timeout_action': 0,
    'allowed_feed_in_w': 0, 'allowed_grid_import_w': 0,
    'unbalanced_support': 1,
}

# Published Labor Self-use Phase C reference (2026-12-22, 249 cycles, 248.507 s;
# docs/research/labor-selfuse-rc-load-experiment-20261222.md §3.3 and
# docs/research/labor-selfuse-phase-control-and-ari-comparison-20261222.md §3.2).
LABOR_PHASE_C_REFERENCE = {
    'label': 'Labor 2026-12-22 Self-use Phase C (capacitors only, 249 cycles)',
    'window_utc': ['2026-12-22T11:21:35.825617+00:00', '2026-12-22T11:25:44.332557+00:00'],
    'n_cycles': 249,
    'battery1_power': 77.671,
    'battery_v_i_w': 80.362,
    'battery1_current': 0.198,
    'battery1_voltage': 405.76,
    'inverter_active_power_total': -59.639,
    'inverter_active_power_l1': 25.060,
    'inverter_active_power_l2': -74.980,
    'inverter_active_power_l3': -9.518,
    'pcc_active_power_total': 0.5622,
    'pcc_active_power_l1': 0.4016,
    'pcc_active_power_l2': -0.2410,
    'pcc_active_power_l3': 0.4016,
    'pcc_current_l1': 7.497,
    'pcc_current_l2': 7.554,
    'pcc_current_l3': 7.287,
    'pcc_mean_current_a': 7.446,
    'pcc_apparent_total_vi_va': 5175.15,
    'pcc_pf_calc_total': 0.0001,
    'pcc_nonactive_total_est': 5175.15,
    'pcc_reactive_power_total': 0.0,
    'pcc_apparent_power_total_reported': 0.0,
    'inverter_reactive_power_total': 0.0,
    'inverter_apparent_power_total_reported': 0.0,
    'inverter_mean_current_a': 0.6773,
    'inverter_apparent_total_vi_va': 470.72,
    'inverter_pf_calc_total': -0.1266,
    'inverter_nonactive_total_est': 466.61,
    'load_active_power_total': 161.08,
    'load_active_power_l1': 110.0,
    'load_active_power_l2': 10.0,
    'load_active_power_l3': 41.084,
    'active_power_load_system_reported': 0.0,
    'pv1_power': 0.0, 'pv2_power': 0.0, 'pv_power_w': 0.0,
    'pv1_voltage': 41.746, 'pv1_current': 0.0,
    'pv2_voltage': 101.20, 'pv2_current': 0.0,
    'dc_bus_voltage': 692.21,
    'residual_p_w': 18.032,
    'residual_vi_w': 20.724,
    'battery1_soc': 79.0,
    'battery1_temperature': 23.0,
    'reported_q_s_pf_caveat': (
        'Reported inverter/PCC reactive, apparent and phase-PF fields are '
        'mask-unsupported/raw zero; S/PF/nonactive here are calculated from V×I.'),
}

METRIC_NAMES = {
    'battery1_power', 'battery1_voltage', 'battery1_current',
    'battery1_soc', 'battery1_temperature',
    'inverter_active_power_total', 'inverter_active_power_l1',
    'inverter_active_power_l2', 'inverter_active_power_l3',
    'inverter_reactive_power_total', 'inverter_reactive_power_l1',
    'inverter_reactive_power_l2', 'inverter_reactive_power_l3',
    'inverter_apparent_power_total_reported',
    'inverter_current_l1', 'inverter_current_l2', 'inverter_current_l3',
    'inverter_power_factor_l1_candidate',
    'inverter_power_factor_l2_candidate',
    'inverter_power_factor_l3_candidate',
    'pcc_active_power_total', 'pcc_active_power_l1',
    'pcc_active_power_l2', 'pcc_active_power_l3',
    'pcc_reactive_power_total', 'pcc_reactive_power_l1',
    'pcc_reactive_power_l2', 'pcc_reactive_power_l3',
    'pcc_apparent_power_total_reported',
    'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3',
    'pcc_power_factor_l1', 'pcc_power_factor_l2', 'pcc_power_factor_l3',
    'power_factor_total_reported',
    'load_active_power_total', 'load_active_power_l1',
    'load_active_power_l2', 'load_active_power_l3',
    'active_power_load_system_reported',
    'active_power_external_generation_reported',
    'pv1_power', 'pv1_voltage', 'pv1_current',
    'pv2_power', 'pv2_voltage', 'pv2_current',
    'dc_bus_voltage', 'inverter_operating_state',
    'ac_voltage_l1', 'ac_voltage_l2', 'ac_voltage_l3', 'ac_frequency',
}


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(UTC)


def fmt_utc(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def read_jsonl(path: Path):
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt', encoding='utf-8') as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def signed_i32(words) -> int:
    hi, lo = int(words[0]) & 0xFFFF, int(words[1]) & 0xFFFF
    u = ((hi << 16) | lo) & 0xFFFFFFFF
    return u - 0x100000000 if u >= 0x80000000 else u


def _add_derived(m: dict) -> dict:
    out = dict(m)
    pv1, pv2 = m.get('pv1_power'), m.get('pv2_power')
    out['pv_power_w'] = (
        (pv1 or 0.0) + (pv2 or 0.0)
        if pv1 is not None and pv2 is not None else None)
    bv, bi = m.get('battery1_voltage'), m.get('battery1_current')
    bp = m.get('battery1_power')
    invt = m.get('inverter_active_power_total')
    out['battery_v_i_w'] = (
        bv * bi if bv is not None and bi is not None else None)
    out['residual_p_w'] = (
        bp + invt - (out['pv_power_w'] or 0.0)
        if bp is not None and invt is not None else None)
    out['residual_vi_w'] = (
        out['battery_v_i_w'] + invt - (out['pv_power_w'] or 0.0)
        if out['battery_v_i_w'] is not None and invt is not None else None)
    for ph in (1, 2, 3):
        v = m.get(f'ac_voltage_l{ph}')
        ip = m.get(f'inverter_current_l{ph}')
        pp = m.get(f'pcc_current_l{ph}')
        inv_s = v * ip if v is not None and ip is not None else None
        pcc_s = v * pp if v is not None and pp is not None else None
        out[f'inverter_apparent_l{ph}_va'] = inv_s
        out[f'pcc_apparent_l{ph}_va'] = pcc_s
        pi = m.get(f'inverter_active_power_l{ph}')
        out[f'inverter_pf_calc_l{ph}'] = (
            pi / inv_s if pi is not None and inv_s not in (None, 0) else None)
        out[f'inverter_nonactive_l{ph}_est'] = (
            math.sqrt(max(0.0, inv_s * inv_s - pi * pi))
            if inv_s is not None and pi is not None else None)
        ppow = m.get(f'pcc_active_power_l{ph}')
        out[f'pcc_pf_calc_l{ph}'] = (
            ppow / pcc_s if ppow is not None and pcc_s not in (None, 0) else None)
        out[f'pcc_nonactive_l{ph}_est'] = (
            math.sqrt(max(0.0, pcc_s * pcc_s - ppow * ppow))
            if pcc_s is not None and ppow is not None else None)
    inv_cur = [m.get(f'inverter_current_l{i}') for i in (1, 2, 3)]
    out['inverter_mean_current_a'] = (
        sum(inv_cur) / 3 if all(x is not None for x in inv_cur) else None)
    pcc_cur = [m.get(f'pcc_current_l{i}') for i in (1, 2, 3)]
    out['pcc_mean_current_a'] = (
        sum(pcc_cur) / 3 if all(x is not None for x in pcc_cur) else None)
    inv_app = [out.get(f'inverter_apparent_l{i}_va') for i in (1, 2, 3)]
    out['inverter_apparent_total_vi_va'] = (
        sum(inv_app) if all(x is not None for x in inv_app) else None)
    inv_na = [out.get(f'inverter_nonactive_l{i}_est') for i in (1, 2, 3)]
    out['inverter_nonactive_total_est'] = (
        sum(inv_na) if all(x is not None for x in inv_na) else None)
    out['inverter_pf_calc_total'] = (
        invt / out['inverter_apparent_total_vi_va']
        if invt is not None and out['inverter_apparent_total_vi_va'] not in (None, 0)
        else None)
    pcc_app = [out.get(f'pcc_apparent_l{i}_va') for i in (1, 2, 3)]
    out['pcc_apparent_total_vi_va'] = (
        sum(pcc_app) if all(x is not None for x in pcc_app) else None)
    pcc_na = [out.get(f'pcc_nonactive_l{i}_est') for i in (1, 2, 3)]
    out['pcc_nonactive_total_est'] = (
        sum(pcc_na) if all(x is not None for x in pcc_na) else None)
    pct = m.get('pcc_active_power_total')
    out['pcc_pf_calc_total'] = (
        pct / out['pcc_apparent_total_vi_va']
        if pct is not None and out['pcc_apparent_total_vi_va'] not in (None, 0)
        else None)
    out['pcc_import_normalized_w'] = (
        -pct if pct is not None else None)
    return out


def load_bundle_rows(bundle_dir: str | Path, device: str = DEVICE) -> list[dict]:
    b = Path(bundle_dir)
    tele = b / 'telemetry'
    cycles = {}
    for r in read_jsonl(tele / 'cycles.jsonl.gz'):
        if r.get('device_id') == device:
            cycles[r['cycle_id']] = r
    values = collections.defaultdict(dict)
    raw = collections.defaultdict(dict)
    last_time = collections.defaultdict(list)
    for r in read_jsonl(tele / 'measurements.jsonl.gz'):
        if r.get('device_id') != device:
            continue
        name = r.get('name')
        if name not in METRIC_NAMES:
            continue
        cid = r['cycle_id']
        v = r.get('value')
        try:
            val = float(v) if v is not None else None
        except (TypeError, ValueError):
            val = None
        values[cid][name] = val
        raw[cid][name] = r.get('raw_words_json')
        if r.get('response_received_at'):
            last_time[cid].append(parse_ts(r['response_received_at']))
    rows = []
    for cid, c in cycles.items():
        if cid not in values:
            continue
        t = (parse_ts(c['completed_at']) if c.get('completed_at')
             else parse_ts(c['started_at']))
        rows.append({
            'time': t,
            'cycle_id': cid,
            'vals': _add_derived(values[cid]),
            'raw': dict(raw[cid]),
            'cycle': c,
            'last_measurement_time': (
                max(last_time[cid]) if last_time[cid] else None),
        })
    rows.sort(key=lambda r: r['time'])
    return rows


def load_csv_rows(path: str | Path, start: datetime | None = None,
                  end: datetime | None = None) -> list[dict]:
    cycles = {}
    p = Path(path)
    opener = gzip.open if str(p).endswith('.gz') else open
    with opener(p, 'rt', encoding='utf-8') as handle:
        for row in csv.DictReader(handle):
            if row.get('device_id') != DEVICE:
                continue
            name = row.get('name')
            if name not in METRIC_NAMES:
                continue
            t = parse_ts(row['cycle_started_at'])
            if start is not None and t < start:
                continue
            if end is not None and t > end:
                continue
            cid = row['cycle_id']
            c = cycles.get(cid)
            if c is None:
                c = {'time': t, 'vals': {}, 'raw': {}}
                cycles[cid] = c
            try:
                val = float(row['value']) if row.get('value') not in ('', 'None', 'null') else None
            except (TypeError, ValueError):
                val = None
            c['vals'][name] = val
            c['raw'][name] = row.get('original_register_words')
    rows = sorted(cycles.values(), key=lambda x: x['time'])
    for r in rows:
        r['vals'] = _add_derived(r['vals'])
    return rows


def decode_readback(command_type: str, readback: dict) -> dict:
    out = {}
    if not isinstance(readback, dict):
        return out
    val = readback.get('value')
    if val is None:
        val = readback.get('decoded')
    words = readback.get('raw_words')
    ct = command_type.replace('prepare_', '')
    if ct == 'operating_mode_transition':
        if isinstance(val, dict) and 'energy_storage_mode' in val:
            out['energy_storage_mode'] = int(val['energy_storage_mode'])
        elif isinstance(words, list) and words:
            out['energy_storage_mode'] = int(words[0])
        elif isinstance(val, (int, float)):
            out['energy_storage_mode'] = int(val)
    elif ct in ('combined_passive_target', 'passive_schedule'):
        if isinstance(val, dict) and all(k in val for k in ('gdes_w', 'blo_w', 'bup_w')):
            for k in ('gdes_w', 'blo_w', 'bup_w'):
                out[k] = float(val[k])
        elif isinstance(words, list) and len(words) >= 6:
            out['gdes_w'] = float(signed_i32(words[0:2]))
            out['blo_w'] = float(signed_i32(words[2:4]))
            out['bup_w'] = float(signed_i32(words[4:6]))
    return out


def load_audit(db_path: str | Path) -> dict:
    db = sqlite3.connect(
        'file:' + str(Path(db_path).resolve()) + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    sessions = {}
    for r in db.execute('SELECT * FROM control_sessions ORDER BY started_at'):
        d = dict(r)
        d['started_dt'] = parse_ts(d['started_at'])
        d['finished_dt'] = parse_ts(d['finished_at']) if d.get('finished_at') else None
        sessions[d['session_id']] = d
    commands = []
    for row in db.execute(
            'SELECT * FROM physical_commands ORDER BY recorded_at, command_audit_id'):
        r = dict(row)
        payload = json.loads(r.get('payload_json') or '{}')
        transmission = json.loads(r.get('transmission_result_json') or '{}')
        readback = json.loads(r.get('readback_json') or '{}')
        electrical_before = json.loads(r.get('electrical_before_json') or '{}')
        electrical_after = json.loads(r.get('electrical_after_json') or '{}')
        ct = str(r.get('command_type') or '')
        decoded = decode_readback(ct, readback)
        commands.append({
            'command_audit_id': int(r['command_audit_id']),
            'session_id': r['session_id'],
            'device_id': r['device_id'],
            'recorded_at': parse_ts(r['recorded_at']),
            'recorded_at_raw': r['recorded_at'],
            'command_type': ct,
            'command_id': payload.get('command_id'),
            'register_hex': payload.get('register_hex'),
            'raw_encoded_words': (
                payload.get('raw_encoded_words')
                or transmission.get('words')),
            'payload_original_value': payload.get('original_value'),
            'payload_proposed_value': payload.get('proposed_value'),
            'physical_transmission': bool(r.get('physical_transmission')),
            'request_status': transmission.get('request_status'),
            'outcome': transmission.get('outcome'),
            'readback_match': readback.get('match'),
            'readback_raw_words': readback.get('raw_words'),
            'readback_decoded': decoded,
            'readback_value': readback.get('value') or readback.get('decoded'),
            'readback_observed_at': (
                parse_ts(readback['observed_at'])
                if readback.get('observed_at') else None),
            'timing': transmission.get('timing') or {},
            'electrical_before': electrical_before or None,
            'electrical_after': electrical_after or None,
            'execution_classification': r.get('execution_classification'),
        })
    events = []
    for row in db.execute(
            'SELECT * FROM control_audit_events ORDER BY event_id'):
        r = dict(row)
        events.append({
            'event_id': int(r['event_id']),
            'session_id': r['session_id'],
            'created_at': parse_ts(r['created_at']),
            'event_type': r['event_type'],
            'payload': json.loads(r.get('payload_json') or '{}'),
        })
    physical_audit = []
    for row in db.execute(
            'SELECT * FROM physical_audit_events ORDER BY sequence'):
        r = dict(row)
        physical_audit.append({
            'sequence': int(r['sequence']),
            'session_id': r['session_id'],
            'created_at': parse_ts(r['created_at']),
            'event_type': r['event_type'],
            'payload': json.loads(r.get('payload_json') or '{}'),
        })
    db.close()
    return {'sessions': sessions, 'commands': commands,
            'events': events, 'physical_audit': physical_audit}


def session_commands(audit: dict, session_id: str) -> list[dict]:
    return [c for c in audit['commands']
            if c['session_id'] == session_id and c['physical_transmission']]


def session_events(audit: dict, session_id: str) -> list[dict]:
    return [e for e in audit['events'] if e['session_id'] == session_id]


def load_original_snapshot(audit: dict, session_id: str) -> dict | None:
    for ev in audit['physical_audit']:
        if (ev['session_id'] == session_id
                and ev['event_type'] == 'physical_session_original_snapshot_preserved'):
            p = ev['payload']
            return {
                'captured_at': fmt_utc(ev['created_at']),
                'original_values': p.get('original_values') or {},
                'original_raw_words': p.get('original_raw_words') or {},
            }
    return None


def replay_session_state(commands: list[dict], baseline: dict | None = None) -> list[dict]:
    state = dict(DEFAULT_STATE)
    if baseline:
        for k, v in baseline.items():
            if k in state and v is not None:
                state[k] = v
    out = []
    for c in commands:
        before = dict(state)
        for k, v in c.get('readback_decoded', {}).items():
            if k in state:
                state[k] = v
        after = dict(state)
        c = dict(c)
        c['state_before'] = before
        c['state_after'] = after
        c['changed_fields'] = {
            k: {'from': before.get(k), 'to': after.get(k)}
            for k in state if before.get(k) != after.get(k)
        }
        out.append(c)
    return out


def stat_block(values) -> dict | None:
    xs = []
    for v in values:
        if isinstance(v, bool) or v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            xs.append(f)
    if not xs:
        return None
    return {
        'n': len(xs),
        'mean': round(statistics.fmean(xs), 4),
        'median': round(statistics.median(xs), 4),
        'min': round(min(xs), 4),
        'max': round(max(xs), 4),
        'std': round(statistics.stdev(xs), 4) if len(xs) > 1 else 0.0,
    }


def summarize_rows(rows: list[dict], start: datetime, end: datetime) -> dict:
    selected = [r for r in rows if start <= r['time'] < end]
    keys = set()
    for r in selected:
        keys.update(r['vals'].keys())
    metrics = {}
    for k in sorted(keys):
        s = stat_block(r['vals'].get(k) for r in selected)
        if s:
            metrics[k] = s
    return {
        'start_utc': fmt_utc(start),
        'end_utc': fmt_utc(end),
        'n_cycles': len(selected),
        'duration_s': round((end - start).total_seconds(), 3),
        'metrics': metrics,
    }


def state_intervals(rows: list[dict], commands_replayed: list[dict],
                    session_start: datetime, session_end: datetime,
                    data_start: datetime, data_end: datetime) -> list[dict]:
    intervals = []
    if data_start < session_start:
        intervals.append({
            'kind': 'pre_session',
            'state_start_utc': fmt_utc(data_start),
            'state_end_utc': fmt_utc(session_start),
            'duration_s': round((session_start - data_start).total_seconds(), 3),
            'configuration': dict(DEFAULT_STATE),
            'command': None,
            'whole': summarize_rows(rows, data_start, session_start),
            'settled_after_5s': None,
        })
    points = [(c['recorded_at'], c) for c in commands_replayed]
    if not points:
        points = []
    starts = [(session_start, None)] + points
    for i, (t, cmd) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else session_end
        if end <= t:
            continue
        settled_start = t + timedelta(seconds=5)
        intervals.append({
            'kind': 'session_baseline' if cmd is None else 'command',
            'state_start_utc': fmt_utc(t),
            'state_end_utc': fmt_utc(end),
            'duration_s': round((end - t).total_seconds(), 3),
            'configuration': dict(DEFAULT_STATE) if cmd is None else cmd['state_after'],
            'command': None if cmd is None else {
                'command_audit_id': cmd['command_audit_id'],
                'recorded_at_utc': fmt_utc(cmd['recorded_at']),
                'command_type': cmd['command_type'],
                'raw_encoded_words': cmd['raw_encoded_words'],
                'readback_raw_words': cmd['readback_raw_words'],
                'readback_decoded': cmd['readback_decoded'],
                'readback_match': cmd['readback_match'],
                'changed_fields': cmd['changed_fields'],
            },
            'whole': summarize_rows(rows, t, end),
            'settled_after_5s': (
                summarize_rows(rows, settled_start, end)
                if settled_start < end else None),
        })
    return intervals


def select_settled_tail(rows: list[dict], command_time: datetime,
                        next_command_time: datetime | None,
                        refs: dict[str, float], tolerance_w: float = 20.0,
                        extend_s: float = 5.0) -> tuple[datetime | None, dict | None]:
    limit = (next_command_time + timedelta(seconds=extend_s)
             if next_command_time is not None
             else rows[-1]['time'] + timedelta(seconds=1))
    matches = []
    for r in rows:
        if not (command_time <= r['time'] < limit):
            continue
        ok = True
        for key, ref in refs.items():
            val = r['vals'].get(key)
            if val is None or abs(val - ref) > tolerance_w:
                ok = False
                break
        if ok:
            matches.append(r)
    if not matches:
        return None, None
    start = matches[0]['time']
    end = matches[-1]['time'] + timedelta(milliseconds=1)
    return start, summarize_rows(rows, start, end)


def metric_mean(summary: dict | None, key: str) -> float | None:
    if not summary:
        return None
    m = summary.get('metrics', {}).get(key)
    return m.get('mean') if m else None


def compact_metrics(summary: dict | None) -> dict:
    if not summary:
        return {}
    keys = (
        'battery1_power', 'battery1_voltage', 'battery1_current',
        'battery_v_i_w', 'battery1_soc', 'battery1_temperature',
        'inverter_active_power_total',
        'inverter_active_power_l1', 'inverter_active_power_l2',
        'inverter_active_power_l3',
        'inverter_reactive_power_total',
        'inverter_apparent_power_total_reported',
        'inverter_mean_current_a', 'inverter_apparent_total_vi_va',
        'inverter_pf_calc_total', 'inverter_nonactive_total_est',
        'pcc_active_power_total', 'pcc_import_normalized_w',
        'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
        'pcc_reactive_power_total', 'pcc_apparent_power_total_reported',
        'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3',
        'pcc_mean_current_a', 'pcc_apparent_total_vi_va',
        'pcc_pf_calc_total', 'pcc_nonactive_total_est',
        'power_factor_total_reported',
        'load_active_power_total', 'load_active_power_l1',
        'load_active_power_l2', 'load_active_power_l3',
        'active_power_load_system_reported',
        'active_power_external_generation_reported',
        'pv1_power', 'pv1_voltage', 'pv1_current',
        'pv2_power', 'pv2_voltage', 'pv2_current',
        'pv_power_w', 'dc_bus_voltage',
        'residual_p_w', 'residual_vi_w',
    )
    return {k: summary['metrics'][k] for k in keys
            if k in summary.get('metrics', {})}


def reconstruct_preset(audit: dict, rows: list[dict], bundle_meta: dict) -> dict:
    sid = PRESET_SESSION_ID
    sess = audit['sessions'].get(sid)
    if sess is None:
        raise ValueError('Preset session not found in audit snapshot')
    cmds = session_commands(audit, sid)
    baseline_snapshot = load_original_snapshot(audit, sid)
    baseline = (baseline_snapshot or {}).get('original_values') or DEFAULT_STATE
    replayed = replay_session_state(cmds, baseline)
    events = session_events(audit, sid)
    preset_events = [e for e in events if e['event_type'].startswith('interactive_control_preset_')]
    started = next((e for e in preset_events
                    if e['event_type'] == 'interactive_control_preset_started'), None)
    completed = next((e for e in preset_events
                      if e['event_type'] == 'interactive_control_preset_completed'), None)
    stages = []
    for order, (stage_id, spec) in enumerate(STAGE_SPECS.items(), start=1):
        ev_start = next((e for e in preset_events
                         if e['event_type'] == 'interactive_control_preset_stage_started'
                         and e['payload'].get('stage_id') == stage_id), None)
        ev_done = next((e for e in preset_events
                        if e['event_type'] == 'interactive_control_preset_stage_completed'
                        and e['payload'].get('stage_id') == stage_id), None)
        command = None
        if ev_start and ev_done:
            inside = [c for c in cmds
                      if ev_start['created_at'] <= c['recorded_at'] <= ev_done['created_at']]
            if len(inside) == 1:
                command = inside[0]
        idx = cmds.index(command) if command in cmds else None
        next_cmd = cmds[idx + 1] if idx is not None and idx + 1 < len(cmds) else None
        response = ev_done['payload'].get('response') if ev_done else None
        readback = ev_done['payload'].get('readback') if ev_done else None
        settled_start = None
        settled_summary = None
        first_battery_target_s = None
        first_all_settled_s = None
        if command:
            target_battery = spec['target'].get('blo_w')
            if target_battery is not None:
                search_end = ((next_cmd['recorded_at'] + timedelta(seconds=5))
                              if next_cmd else rows[-1]['time'] + timedelta(seconds=1))
                for r in rows:
                    if not (command['recorded_at'] <= r['time'] < search_end):
                        continue
                    bp = r['vals'].get('battery1_power')
                    if first_battery_target_s is None and bp is not None and abs(bp - target_battery) <= 20:
                        first_battery_target_s = round(
                            (r['time'] - command['recorded_at']).total_seconds(), 3)
            if stage_id in SETTLED_REFS:
                # Short stages need a small post-command extension to capture the
                # telemetry cycle that still reports the prior state after the
                # next write; the long final stage stops at the operator command.
                extend_s = 0.0 if stage_id == 'final_100w' else 5.0
                settled_start, settled_summary = select_settled_tail(
                    rows, command['recorded_at'],
                    next_cmd['recorded_at'] if next_cmd else None,
                    SETTLED_REFS[stage_id], extend_s=extend_s)
                if settled_start:
                    first_all_settled_s = round(
                        (settled_start - command['recorded_at']).total_seconds(), 3)
        stages.append({
            'stage_index': order,
            'stage_id': stage_id,
            'label': spec['label'],
            'target_values': spec['target'],
            'expected_raw_words': spec['raw_words'],
            'expected_register_hex': spec['register_hex'],
            'started_at_utc': fmt_utc(ev_start['created_at']) if ev_start else None,
            'completed_at_utc': fmt_utc(ev_done['created_at']) if ev_done else None,
            'stage_event_duration_s': (
                round((ev_done['created_at'] - ev_start['created_at']).total_seconds(), 3)
                if ev_start and ev_done else None),
            'command_audit_id': command['command_audit_id'] if command else None,
            'command_recorded_at_utc': (
                fmt_utc(command['recorded_at']) if command else None),
            'command_raw_words': command['raw_encoded_words'] if command else None,
            'command_original_value': (
                command['payload_original_value'] if command else None),
            'command_proposed_value': (
                command['payload_proposed_value'] if command else None),
            'command_readback_raw_words': (
                command['readback_raw_words'] if command else None),
            'command_readback_match': (
                command['readback_match'] if command else None),
            'command_readback_observed_at_utc': (
                fmt_utc(command['readback_observed_at']) if command else None),
            'raw_words_match_expected': (
                command['raw_encoded_words'] == spec['raw_words']
                if command else False),
            'response_verified': (
                bool(response.get('verified')) if response else None),
            'response_stable_cycles': (
                response.get('stable_cycles') if response else None),
            'response_fresh_cycles': (
                response.get('fresh_cycles') if response else None),
            'response_last_observed_at_utc': (
                response.get('last_observed_at') if response else None),
            'response_samples': response.get('samples') if response else None,
            'response_band': response.get('message') if response else None,
            'stage_completed_duration_from_command_s': (
                round((ev_done['created_at'] - command['recorded_at']).total_seconds(), 3)
                if ev_done and command else None),
            'next_command_at_utc': fmt_utc(next_cmd['recorded_at']) if next_cmd else None,
            'command_to_next_command_s': (
                round((next_cmd['recorded_at'] - command['recorded_at']).total_seconds(), 3)
                if command and next_cmd else None),
            'first_battery_target_s': first_battery_target_s,
            'first_all_metrics_settled_s': first_all_settled_s,
            'settled_tail_start_utc': fmt_utc(settled_start),
            'settled_tail': {
                'n_cycles': settled_summary['n_cycles'] if settled_summary else 0,
                'duration_s': settled_summary['duration_s'] if settled_summary else 0.0,
                'metrics': compact_metrics(settled_summary),
            } if settled_summary else None,
            'settled_tail_to_next_command_s': (
                round((next_cmd['recorded_at'] - settled_start).total_seconds(), 3)
                if next_cmd and settled_start else None),
            'readback': readback,
        })
    session_cmds = replayed
    # Commands after the last automated stage: operator manual mode switch and restoration.
    post_stage_commands = session_cmds[len(stages):] if len(session_cmds) >= len(stages) else []
    # Identify restoration commands from physical audit restoration attempts
    # (linked through the proposal command_id), never from wall-clock guesses.
    restore_command_ids = set()
    for ev in audit['physical_audit']:
        if (ev['session_id'] == sid
                and ev['event_type'] == 'physical_command_attempt_prepared'
                and ev['payload'].get('action') == 'restore'):
            command_obj = ev['payload'].get('command') or {}
            if command_obj.get('command_id'):
                restore_command_ids.add(command_obj['command_id'])
    restore_cmd_ids = {
        c['command_audit_id'] for c in cmds
        if c.get('command_id') in restore_command_ids}
    follow_up = []
    for c in session_cmds:
        if c['command_audit_id'] in {s.get('command_audit_id') for s in stages}:
            continue
        follow_up.append({
            'command_audit_id': c['command_audit_id'],
            'recorded_at_utc': fmt_utc(c['recorded_at']),
            'command_type': c['command_type'],
            'raw_words': c['raw_encoded_words'],
            'readback_raw_words': c['readback_raw_words'],
            'readback_match': c['readback_match'],
            'changed_fields': c['changed_fields'],
            'role': ('restoration' if c['command_audit_id'] in restore_cmd_ids
                     else 'operator_post_preset'),
            'state_after': c['state_after'],
        })
    final_interval = None
    data_start = rows[0]['time'] if rows else sess['started_dt']
    data_end = rows[-1]['time'] + timedelta(milliseconds=1)
    intervals = state_intervals(
        rows, replayed, sess['started_dt'],
        sess['finished_dt'] or data_end, data_start, data_end)
    pre_summary = summarize_rows(rows, data_start, sess['started_dt'])
    post_mode0_summary = summarize_rows(
        rows, sess['finished_dt'], data_end) if sess['finished_dt'] else None
    preset_end_time = parse_ts('2026-12-22T15:33:41.664223Z')  # operator mode 0
    final_mode0_after_manual = summarize_rows(
        rows, parse_ts('2026-12-22T15:33:41.664223Z'),
        parse_ts('2026-12-22T15:34:02.299171Z'))
    restoration_event = next(
        (e for e in events
         if e['event_type'] == 'interactive_control_restore_requested'), None)
    def stage_ok(s):
        response_ok = (True if s['response_verified'] is None
                       else bool(s['response_verified']))
        return bool(s['command_audit_id'] and s['raw_words_match_expected']
                    and s['command_readback_match'] and response_ok)

    skipped = [s['stage_id'] for s in stages if not stage_ok(s)]
    completed_count = sum(1 for s in stages if stage_ok(s))
    already_at_target = []
    for s in stages[1:]:
        cmd = next((c for c in cmds
                    if c['command_audit_id'] == s['command_audit_id']), None)
        if cmd:
            before = cmd.get('state_before') or {}
            tgt = s['target_values']
            if all(abs(float(before.get(k, 0)) - float(tgt[k])) < 1e-9 for k in tgt):
                already_at_target.append(s['stage_id'])
    return {
        'session': {
            'session_id': sid,
            'started_at_utc': sess['started_at'],
            'finished_at_utc': sess['finished_at'],
            'status': sess['status'],
            'firmware': sess['firmware'],
            'device_id': sess['device_id'],
        },
        'initial_configuration': baseline_snapshot,
        'audit_snapshot_events': [
            {
                'event_id': e['event_id'],
                'created_at_utc': fmt_utc(e['created_at']),
                'event_type': e['event_type'],
                'summary': e['payload'].get('summary'),
                'stage_id': e['payload'].get('stage_id'),
                'status': e['payload'].get('status'),
            } for e in preset_events
        ],
        'preset_started_at_utc': fmt_utc(started['created_at']) if started else None,
        'preset_completed_at_utc': fmt_utc(completed['created_at']) if completed else None,
        'preset_total_duration_s': (
            round((completed['created_at'] - started['created_at']).total_seconds(), 3)
            if started and completed else None),
        'success_criteria': completed['payload'].get('success_criteria') if completed else None,
        'outcome': completed['payload'].get('outcome') if completed else None,
        'message': completed['payload'].get('message') if completed else None,
        'stages': stages,
        'stages_planned': len(STAGE_SPECS),
        'stages_completed': completed_count,
        'skipped_or_failed_stages': skipped,
        'already_at_target_stages': already_at_target,
        'physical_commands': [
            {
                'command_audit_id': c['command_audit_id'],
                'recorded_at_utc': fmt_utc(c['recorded_at']),
                'command_type': c['command_type'],
                'physical_transmission': c['physical_transmission'],
                'raw_encoded_words': c['raw_encoded_words'],
                'readback_raw_words': c['readback_raw_words'],
                'readback_decoded': c['readback_decoded'],
                'readback_match': c['readback_match'],
                'request_status': c['request_status'],
                'outcome': c['outcome'],
                'changed_fields': c['changed_fields'],
            } for c in session_cmds
        ],
        'post_preset_commands': follow_up,
        'restoration_audit_event': {
            'created_at_utc': fmt_utc(restoration_event['created_at']),
            'status': restoration_event['payload'].get('status'),
            'result_classification': restoration_event['payload'].get('result_classification'),
            'step_statuses': restoration_event['payload'].get('step_statuses'),
            'summary': restoration_event['payload'].get('summary'),
        } if restoration_event else None,
        'current_at_snapshot_state': {
            'mode': replayed[-1]['state_after'].get('energy_storage_mode') if replayed else None,
            'gdes_w': replayed[-1]['state_after'].get('gdes_w') if replayed else None,
            'blo_w': replayed[-1]['state_after'].get('blo_w') if replayed else None,
            'bup_w': replayed[-1]['state_after'].get('bup_w') if replayed else None,
            'session_status': sess['status'],
            'restoration_obligation_at_snapshot': (
                sess['status'] != 'ended_after_physical_restoration'),
        },
        'operating_point_summaries': {
            'pre_session_15_15_to_session_start': {
                'n_cycles': pre_summary['n_cycles'],
                'duration_s': pre_summary['duration_s'],
                'metrics': compact_metrics(pre_summary)},
            'mode0_after_manual_mode_switch': {
                'n_cycles': final_mode0_after_manual['n_cycles'],
                'duration_s': final_mode0_after_manual['duration_s'],
                'metrics': compact_metrics(final_mode0_after_manual)},
            'restored_mode0_tail_to_snapshot_end': {
                'n_cycles': post_mode0_summary['n_cycles'] if post_mode0_summary else 0,
                'duration_s': post_mode0_summary['duration_s'] if post_mode0_summary else 0.0,
                'metrics': compact_metrics(post_mode0_summary)},
        },
        'state_intervals': intervals,
        'bundle_integrity': bundle_meta,
    }


def verify_bundle_manifest(bundle_dir: str | Path) -> dict:
    b = Path(bundle_dir)
    manifest_path = b / 'manifest.json'
    sums_path = b / 'SHA256SUMS'
    if not manifest_path.is_file() or not sums_path.is_file():
        return {'bundle': b.name, 'verified': None, 'reason': 'manifest_missing'}
    manifest = json.loads(manifest_path.read_text())
    files = manifest.get('files') or {}

    def sha(p: Path) -> str:
        h = hashlib.sha256()
        with p.open('rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                h.update(chunk)
        return h.hexdigest()

    mismatches = []
    checked = 0
    for rel, meta in files.items():
        p = b / rel
        if not p.is_file():
            mismatches.append(rel + ':missing')
            continue
        checked += 1
        if sha(p) != meta.get('sha256'):
            mismatches.append(rel)
    return {
        'bundle': b.name,
        'verified': not mismatches,
        'files_checked': checked,
        'declared_files': len(files),
        'mismatches': mismatches,
        'contract': manifest.get('contract'),
        'created_at': manifest.get('created_at'),
    }


def aux_diagnostics(bundle_dir: str | Path, start: datetime,
                    end: datetime) -> dict:
    b = Path(bundle_dir)
    snaps = {r['snapshot_id']: r for r in read_jsonl(
        b / 'telemetry' / 'auxiliary_snapshots.jsonl.gz')}
    blocks = {r['block_id']: r for r in read_jsonl(
        b / 'telemetry' / 'auxiliary_blocks.jsonl.gz')}
    items = []
    for r in read_jsonl(b / 'telemetry' / 'auxiliary_values.jsonl.gz'):
        blk = blocks.get(r.get('block_id')) or {}
        snap = snaps.get(blk.get('snapshot_id')) or {}
        t_raw = snap.get('started_at') or snap.get('completed_at')
        if not t_raw:
            continue
        try:
            t = parse_ts(t_raw)
        except ValueError:
            continue
        items.append((t, snap.get('kind'), blk.get('parameter_id'),
                      r.get('value_json'), blk.get('raw_words_json')))
    in_window = [x for x in items if start <= x[0] <= end]
    def parse_value(v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except ValueError:
                return v
        return v
    limits = collections.Counter()
    alarms = collections.Counter()
    faults = collections.Counter()
    bms = []
    for t, kind, param, val, raw in in_window:
        if param == 'battery_current_limits':
            v = parse_value(val)
            fields = ({k: x.get('value') for k, x in v['fields'].items()}
                      if isinstance(v, dict) and 'fields' in v else v)
            limits[(raw, json.dumps(fields, sort_keys=True))] += 1
        elif param == 'bms_alarms':
            alarms[raw] += 1
        elif param and param.startswith('fault_words_'):
            faults[raw] += 1
        elif param == 'bms_realtime':
            v = parse_value(val)
            if isinstance(v, dict) and 'fields' in v:
                bms.append((t.isoformat(), {
                    k: x.get('value') for k, x in v['fields'].items()}, raw))
    internal = []
    seen = set()
    for t, kind, param, val, raw in items:
        if kind == 'diagnostics_internal' and param in ('internal_a', 'internal_b'):
            key = (t.isoformat(), param)
            if key in seen:
                continue
            seen.add(key)
            v = parse_value(val)
            fields = ({k: x.get('value') for k, x in v['fields'].items()}
                      if isinstance(v, dict) and 'fields' in v else v)
            internal.append({
                'time_utc': t.isoformat(),
                'parameter_id': param,
                'raw_words': raw,
                'values': fields,
            })
    internal_in_window = [x for x in internal
                          if start <= parse_ts(x['time_utc']) <= end]
    nearest_before = max(
        [x for x in internal if parse_ts(x['time_utc']) < start],
        key=lambda x: x['time_utc'], default=None)
    nearest_after = min(
        [x for x in internal if parse_ts(x['time_utc']) > end],
        key=lambda x: x['time_utc'], default=None)
    return {
        'window_utc': [fmt_utc(start), fmt_utc(end)],
        'battery_current_limits_distinct': [
            {'raw_words': k[0], 'decoded': json.loads(k[1]), 'count': n}
            for k, n in limits.items()],
        'bms_alarms_distinct': [
            {'raw_words': k, 'count': n} for k, n in alarms.items()],
        'fault_words_distinct': [
            {'raw_words': k, 'count': n} for k, n in faults.items()],
        'fault_words_all_zero': all(
            all(int(w) == 0 for w in json.loads(k)) for k in faults),
        'bms_realtime_samples': bms[:2] + (bms[-1:] if len(bms) > 2 else []),
        'bms_realtime_sample_count': len(bms),
        'internal_snapshots_in_window': internal_in_window,
        'nearest_internal_before_window': nearest_before,
        'nearest_internal_after_window': nearest_after,
        'note': ('BMS/diagnostic fields are documented_unverified; no internal '
                 'snapshot falls inside both the preset and original manual '
                 'stage windows; nearest before/after are reported.'),
    }


def build_operating_point(label: str, source: str, summary: dict | None,
                          configuration: dict | None = None) -> dict:
    return {
        'label': label,
        'source': source,
        'configuration': configuration,
        'n_cycles': summary['n_cycles'] if summary else 0,
        'duration_s': summary['duration_s'] if summary else 0.0,
        'start_utc': summary['start_utc'] if summary else None,
        'end_utc': summary['end_utc'] if summary else None,
        'metrics': compact_metrics(summary),
    }


def compare_point(a: dict, b: dict) -> dict:
    keys = (
        'battery1_power', 'battery_v_i_w', 'battery1_current',
        'battery1_voltage', 'inverter_active_power_total',
        'inverter_active_power_l1', 'inverter_active_power_l2',
        'inverter_active_power_l3', 'pcc_active_power_total',
        'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
        'pcc_mean_current_a', 'pcc_apparent_total_vi_va',
        'pcc_pf_calc_total', 'pcc_nonactive_total_est',
        'load_active_power_total', 'active_power_load_system_reported',
        'dc_bus_voltage', 'residual_p_w', 'residual_vi_w',
    )
    diffs = {}
    for k in keys:
        va = metric_mean(a, k)
        vb = metric_mean(b, k)
        if va is not None and vb is not None:
            diffs[k] = round(va - vb, 3)
    phase_keys = ('inverter_active_power_l1', 'inverter_active_power_l2',
                  'inverter_active_power_l3')
    phase_diffs = [abs(diffs[k]) for k in phase_keys if k in diffs]
    return {
        'a_label': a.get('label'), 'b_label': b.get('label'),
        'differences_a_minus_b': diffs,
        'max_abs_inverter_phase_difference_w': (
            max(phase_diffs) if phase_diffs else None),
    }


def load_dec19_context(evidence_root: Path, audit: dict) -> dict:
    snap_102453 = evidence_root / 'experiment-20261219T102453Z-production-snapshot'
    snap_144857 = evidence_root / 'experiment-20261219T144857Z-state-dependent-passive'
    rows_early = load_csv_rows(
        snap_102453 / 'ari_decoded.csv.gz',
        parse_ts('2026-12-19T10:03:00Z'), parse_ts('2026-12-19T10:26:00Z')) \
        if (snap_102453 / 'ari_decoded.csv.gz').is_file() else []
    rows_late = load_csv_rows(
        snap_144857 / 'ari_decoded.csv.gz',
        parse_ts('2026-12-19T10:58:00Z'), parse_ts('2026-12-19T15:12:00Z')) \
        if (snap_144857 / 'ari_decoded.csv.gz').is_file() else []

    def settled(rows, start, end):
        return summarize_rows(rows, parse_ts(start), parse_ts(end))

    out = {}
    if rows_early:
        out['pre_trigger_lowbranch_10_04_18_to_10_12_39'] = build_operating_point(
            'Dec19 pre-trigger Passive low-charge branch (Blo<=200, Gdes swept)',
            'experiment-20261219T102453Z',
            summarize_rows(rows_early, parse_ts('2026-12-19T10:04:18.551908Z'),
                           parse_ts('2026-12-19T10:12:39.283112Z')),
            {'mode': 3, 'triggered': False})
        out['blo320_trigger_settled_after_5s'] = build_operating_point(
            'Dec19 zero-PV high-Blo trigger Blo=320/Bup=400/Gdes=0 (settled)',
            'experiment-20261219T102453Z',
            summarize_rows(rows_early, parse_ts('2026-12-19T10:12:44.283112Z'),
                           parse_ts('2026-12-19T10:13:20.885063Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 320, 'bup_w': 400})
        out['blo66_after_trigger_settled_after_5s'] = build_operating_point(
            'Dec19 zero-PV post-trigger Blo=66/Bup=400/Gdes=0 (settled)',
            'experiment-20261219T102453Z',
            summarize_rows(rows_early, parse_ts('2026-12-19T10:13:38.963723Z'),
                           parse_ts('2026-12-19T10:14:01.705502Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 66, 'bup_w': 400})
        out['blo50_after_trigger_settled_after_5s'] = build_operating_point(
            'Dec19 zero-PV post-trigger Blo=50/Bup=400/Gdes=0 (settled)',
            'experiment-20261219T102453Z',
            summarize_rows(rows_early, parse_ts('2026-12-19T10:14:06.705502Z'),
                           parse_ts('2026-12-19T10:25:12.896160Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 50, 'bup_w': 400})
    if rows_late:
        out['blo330_trigger_settled_after_5s'] = build_operating_point(
            'Dec19 zero-PV high-Blo trigger Blo=330/Bup=400/Gdes=0 (settled)',
            'experiment-20261219T144857Z',
            summarize_rows(rows_late, parse_ts('2026-12-19T10:59:43.960700Z'),
                           parse_ts('2026-12-19T10:59:58.328668Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 330, 'bup_w': 400})
        out['blo50_after_330_settled_after_5s'] = build_operating_point(
            'Dec19 zero-PV Blo=50/Bup=400/Gdes=0 after 330 trigger (settled)',
            'experiment-20261219T144857Z',
            summarize_rows(rows_late, parse_ts('2026-12-19T11:00:03.328668Z'),
                           parse_ts('2026-12-19T11:04:01.318262Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 50, 'bup_w': 400})
        out['pv_supported_blo350_settled_after_5s'] = build_operating_point(
            'Dec19 PV-supported Passive Blo=350/Bup=400/Gdes=0 (PV~185 W)',
            'experiment-20261219T144857Z',
            summarize_rows(rows_late, parse_ts('2026-12-19T11:07:17.160912Z'),
                           parse_ts('2026-12-19T11:07:49.586858Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 350, 'bup_w': 400,
             'pv_supported': True})
        out['pv_supported_blo100_settled_after_5s'] = build_operating_point(
            'Dec19 PV-supported Passive Blo=100/Bup=400/Gdes=0 (PV~186 W)',
            'experiment-20261219T144857Z',
            summarize_rows(rows_late, parse_ts('2026-12-19T15:02:10.347648Z'),
                           parse_ts('2026-12-19T15:05:08.807646Z')),
            {'mode': 3, 'gdes_w': 0, 'blo_w': 100, 'bup_w': 400,
             'pv_supported': True})
    return out


def classification(preset: dict, original_points: dict,
                   supplemental_points: dict, dec19: dict) -> dict:
    p350 = preset['stages'][1]['settled_tail']['metrics']
    p150 = preset['stages'][2]['settled_tail']['metrics']
    p100 = preset['stages'][3]['settled_tail']['metrics']
    o350 = original_points['350']['metrics']
    o150 = original_points['150']['metrics']
    o100 = original_points['100']['metrics']

    def m(d, k):
        v = d.get(k)
        return v.get('mean') if isinstance(v, dict) else None

    diffs = {}
    diff_keys = (
        'battery1_power', 'battery_v_i_w', 'battery1_current',
        'battery1_voltage', 'inverter_active_power_total',
        'inverter_active_power_l1', 'inverter_active_power_l2',
        'inverter_active_power_l3', 'pcc_active_power_total',
        'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
        'pcc_mean_current_a', 'pcc_apparent_total_vi_va',
        'pcc_pf_calc_total', 'pcc_nonactive_total_est',
        'load_active_power_total', 'active_power_load_system_reported',
        'dc_bus_voltage', 'residual_p_w', 'residual_vi_w')
    for stage, newm, oldm in (('350', p350, o350), ('150', p150, o150),
                              ('100', p100, o100)):
        diffs[stage] = {
            k: (round(m(newm, k) - m(oldm, k), 3)
                if m(newm, k) is not None and m(oldm, k) is not None else None)
            for k in diff_keys
        }
    register_ok = all(
        s['raw_words_match_expected'] and s['command_readback_match']
        for s in preset['stages'])
    battery_targets_ok = all(
        s['settled_tail'] and abs(m(s['settled_tail']['metrics'], 'battery1_power') - blo) <= 5
        for s, blo in ((preset['stages'][1], 350),
                       (preset['stages'][2], 150),
                       (preset['stages'][3], 100)))
    inverter_total_close = all(
        abs(diffs[k]['inverter_active_power_total'] or 0) <= 5.0
        for k in ('350', '150', '100'))
    pcc_total_close = all(
        abs(diffs[k]['pcc_active_power_total'] or 0) <= 10.0
        for k in ('350', '150', '100'))
    stage3 = preset['stages'][2]
    intermediate_dwell = stage3['command_to_next_command_s']
    intermediate_settled_to_advance = stage3['settled_tail_to_next_command_s']
    return {
        'A_register_settings_reproduced': {
            'result': bool(register_ok),
            'evidence': ('All four stages issued expected FC16 raw words with immediate '
                         'FC03 readback match; no skipped stage.'),
        },
        'B_battery_charging_response': {
            'result_reported_telemetry': bool(battery_targets_ok),
            'historical_plateaus_reached': ['350 W', '150 W', '100 W'],
            'historical_dwell_reproduced': False,
            'intermediate_settled_dwell_s': intermediate_settled_to_advance,
            'intermediate_total_command_dwell_s': intermediate_dwell,
            'final_100w_sustained_window_s': preset['stages'][3]['command_to_next_command_s'],
            'independent_dc_measurement_available': False,
            'classification': ('yes at SOFAR-reported telemetry; 150 W intermediate '
                               'only brief (not sustained); physical DC not independently metered'),
        },
        'C_inverter_ac_operating_point': {
            'result_reported_telemetry': bool(inverter_total_close),
            'differences_new_minus_original_w': {k: diffs[k]['inverter_active_power_total'] for k in diffs},
            'independent_ac_terminal_measurement_available': False,
            'classification': 'yes at reported totals/phases within quantisation; physical terminal not independently metered',
        },
        'D_pcc_operating_point': {
            'result_reported_registers': bool(pcc_total_close),
            'differences_new_minus_original_w': {k: diffs[k]['pcc_active_power_total'] for k in diffs},
            'independent_emoni_observation_consistent_with_zero_grid': False,
            'near_zero_grid_achieved': False,
            'independent_pcc_point_reproduced': None,
            'classification': ('historical SOFAR-reported PCC registers reproduced; '
                               'independent Emonio ~100 W import at ~100 W charging contradicts '
                               'zero-grid objective and favorable earlier ~37.69 W at 150 W; '
                               'operator-supplied without raw timestamped record'),
        },
        'E_phase_specific_distribution': {
            'result_reported_telemetry': True,
            'inverter_phase_differences_100w_w': {
                k: diffs['100'][k] for k in
                ('inverter_active_power_l1', 'inverter_active_power_l2', 'inverter_active_power_l3')
                if k in diffs['100']},
            'independent_phase_measurement_available': False,
            'classification': 'yes at reported phase/current/PF pattern (10 W quantisation); phase Q mask-unsupported; not independently metered',
        },
        'F_desired_independent_physical_energy_balance': {
            'achieved': False,
            'residual_p_new_100w': m(p100, 'residual_p_w'),
            'residual_p_original_100w': m(o100, 'residual_p_w'),
            'residual_p_labor_phase_c': LABOR_PHASE_C_REFERENCE['residual_p_w'],
            'classification': ('not achieved/not demonstrated: independent Emonio ~100 W '
                               'grid import during ~100 W battery charging; SOFAR residual '
                               'remains positive; no synchronized independent AC/DC balance'),
        },
    }


def build_summary(args) -> dict:
    root = Path(args.evidence_root)
    preset_bundle = Path(args.preset_bundle)
    supp_bundle = Path(args.supplemental_bundle)
    original_bundles = [Path(p) for p in args.original_bundle]
    rows_preset = load_bundle_rows(preset_bundle)
    rows_supp = load_bundle_rows(supp_bundle) if supp_bundle.exists() else []
    rows_orig = []
    for b in original_bundles:
        if b.exists():
            rows_orig.extend(load_bundle_rows(b))
    dedup = {r['cycle_id']: r for r in rows_orig}
    rows_orig = sorted(dedup.values(), key=lambda r: r['time'])
    audit_db = preset_bundle / 'audit' / 'control-audit.sqlite'
    audit = load_audit(audit_db)
    preset = reconstruct_preset(audit, rows_preset,
                                verify_bundle_manifest(preset_bundle))
    if supp_bundle.exists():
        preset.setdefault('supporting_bundles', []).append(
            verify_bundle_manifest(supp_bundle))

    # Original manual §9.23 operating points (published settled intervals after 5 s guard).
    orig_cmds = session_commands(audit, ORIGINAL_SESSION_ID)
    orig_by_id = {c['command_audit_id']: c for c in orig_cmds}
    def original_point(label, start, end, config):
        return build_operating_point(
            label, 'original_manual_20261222', summarize_rows(
                rows_orig, parse_ts(start), parse_ts(end)), config)
    original_points = {
        '350': original_point(
            'Original manual 350 W settled after 5 s',
            '2026-12-22T14:48:06.588Z', '2026-12-22T14:48:17.651Z',
            {'mode': 3, 'gdes_w': -100, 'blo_w': 350, 'bup_w': 400}),
        '150': original_point(
            'Original manual 150 W settled after 5 s',
            '2026-12-22T14:48:22.651Z', '2026-12-22T14:55:31.974Z',
            {'mode': 3, 'gdes_w': -100, 'blo_w': 150, 'bup_w': 400}),
        '100': original_point(
            'Original manual 100 W settled after 5 s',
            '2026-12-22T14:55:36.974Z', '2026-12-22T15:02:45.646Z',
            {'mode': 3, 'gdes_w': -100, 'blo_w': 100, 'bup_w': 400}),
        '110': original_point(
            'Original manual 110 W settled after 5 s',
            '2026-12-22T15:02:50.646Z', '2026-12-22T15:03:37.292Z',
            {'mode': 3, 'gdes_w': -100, 'blo_w': 110, 'bup_w': 400}),
        'lowbranch_166_200': original_point(
            'Original manual pre-trigger low branch (Blo 166/200, Gdes swept)',
            '2026-12-22T14:46:07.488Z', '2026-12-22T14:48:01.588Z',
            {'mode': 3, 'triggered': False}),
        'pre_session_14_34_to_14_45_55': original_point(
            'Original manual pre-session Self-use context',
            '2026-12-22T14:34:27.161992Z', '2026-12-22T14:45:55.792419Z',
            {'mode': 0}),
        'final_mode0_tail60': original_point(
            'Original manual final Self-use mode 0 tail 60 s',
            '2026-12-22T15:04:29.281Z', '2026-12-22T15:05:29.281Z',
            {'mode': 0}),
    }
    orig_state_intervals = []
    if rows_orig and ORIGINAL_SESSION_ID in audit['sessions']:
        orig_sess = audit['sessions'][ORIGINAL_SESSION_ID]
        orig_state_intervals = state_intervals(
            rows_orig, replay_session_state(orig_cmds, DEFAULT_STATE),
            orig_sess['started_dt'],
            orig_sess['finished_dt'] or rows_orig[-1]['time'],
            rows_orig[0]['time'], rows_orig[-1]['time'] + timedelta(milliseconds=1))

    # Supplemental 2026-12-22 operator sessions (15:07:47 and 15:12:16 UTC).
    supp_points = {}
    supp_sessions = {}
    if rows_supp:
        for short, sid in SUPPLEMENTAL_SESSIONS.items():
            sess = audit['sessions'].get(sid)
            if not sess:
                continue
            cmds = session_commands(audit, sid)
            replayed = replay_session_state(cmds, DEFAULT_STATE)
            ints = state_intervals(
                rows_supp, replayed, sess['started_dt'],
                sess['finished_dt'] or rows_supp[-1]['time'],
                rows_supp[0]['time'], rows_supp[-1]['time'] + timedelta(milliseconds=1))
            supp_sessions[short] = {
                'session_id': sid,
                'started_at_utc': sess['started_at'],
                'finished_at_utc': sess['finished_at'],
                'status': sess['status'],
                'state_intervals': [
                    {
                        'start_utc': it['state_start_utc'],
                        'end_utc': it['state_end_utc'],
                        'duration_s': it['duration_s'],
                        'configuration': {
                            k: it['configuration'].get(k) for k in
                            ('energy_storage_mode', 'gdes_w', 'blo_w', 'bup_w')},
                        'whole_battery_w': metric_mean(it['whole'], 'battery1_power'),
                        'whole_inverter_w': metric_mean(it['whole'], 'inverter_active_power_total'),
                        'whole_pcc_raw_w': metric_mean(it['whole'], 'pcc_active_power_total'),
                        'settled_metrics': compact_metrics(it['settled_after_5s']),
                    } for it in ints],
            }
        # Named supplemental operating points derived from session command intervals.
        def supplemental_point(label, start, end, config):
            return build_operating_point(
                label, 'supplemental_20261222', summarize_rows(
                    rows_supp, parse_ts(start), parse_ts(end)), config)
        supp_points['054_blo100_g0_lowbranch'] = supplemental_point(
            'Supplemental 054ff3bb Blo=100/Gdes=0 pre-trigger low branch',
            '2026-12-22T15:08:05.776962Z', '2026-12-22T15:08:36.480279Z',
            {'mode': 3, 'gdes_w': 0, 'blo_w': 100, 'bup_w': 400, 'triggered': False})
        supp_points['054_blo338_g0'] = supplemental_point(
            'Supplemental 054ff3bb Blo=338/Bup=400/Gdes=0 trigger',
            '2026-12-22T15:08:41.480279Z', '2026-12-22T15:08:49.741922Z',
            {'mode': 3, 'gdes_w': 0, 'blo_w': 338, 'bup_w': 400})
        supp_points['054_blo100_after338'] = supplemental_point(
            'Supplemental 054ff3bb Blo=100/Bup=400/Gdes=0 after 338 trigger (settled)',
            '2026-12-22T15:08:54.741922Z', '2026-12-22T15:09:26.370533Z',
            {'mode': 3, 'gdes_w': 0, 'blo_w': 100, 'bup_w': 400})
        supp_points['054_blo304_g0'] = supplemental_point(
            'Supplemental 054ff3bb Blo=304/Bup=400/Gdes=0 after trigger (settled)',
            '2026-12-22T15:09:31.370533Z', '2026-12-22T15:09:48.697226Z',
            {'mode': 3, 'gdes_w': 0, 'blo_w': 304, 'bup_w': 400})
        supp_points['054_blo100_g-100'] = supplemental_point(
            'Supplemental 054ff3bb Blo=100/Bup=400/Gdes=-100 after trigger (settled)',
            '2026-12-22T15:09:53.697226Z', '2026-12-22T15:10:27.289036Z',
            {'mode': 3, 'gdes_w': -100, 'blo_w': 100, 'bup_w': 400})
        supp_points['6bc_blo50_g0'] = supplemental_point(
            'Supplemental 6bc55b5a Blo=50/Bup=400/Gdes=0 after restoration/new session (settled)',
            '2026-12-22T15:12:39.097725Z', '2026-12-22T15:14:34.206338Z',
            {'mode': 3, 'gdes_w': 0, 'blo_w': 50, 'bup_w': 400, 'triggered': False})

    dec19 = load_dec19_context(root, audit)

    # New preset settled operating points for convenient comparison.
    new_points = {}
    # Build exact new settled-tail operating point dicts from stored compact metrics.
    for key, idx in (('350', 1), ('150', 2), ('100', 3)):
        st = preset['stages'][idx]
        new_points[key] = {
            'label': f'New preset {key} W settled tail',
            'source': 'preset_20261222',
            'configuration': {
                'mode': 3, 'gdes_w': -100, 'blo_w': int(key), 'bup_w': 400},
            'n_cycles': st['settled_tail']['n_cycles'],
            'duration_s': st['settled_tail']['duration_s'],
            'start_utc': st['settled_tail_start_utc'],
            'end_utc': fmt_utc(
                parse_ts(st['settled_tail_start_utc'])
                + timedelta(seconds=st['settled_tail']['duration_s'])),
            'metrics': st['settled_tail']['metrics'],
        }

    comparisons = {
        'new_vs_original_350': compare_point(new_points['350'], original_points['350']),
        'new_vs_original_150': compare_point(new_points['150'], original_points['150']),
        'new_vs_original_100': compare_point(new_points['100'], original_points['100']),
    }
    # Compact comparison matrix for the report/assertions.
    matched = {
        '350': {
            'new_preset': new_points['350'],
            'original_manual': original_points['350'],
            'dec19_zero_pv_blo320': dec19.get('blo320_trigger_settled_after_5s'),
            'dec19_pv_supported_blo350': dec19.get('pv_supported_blo350_settled_after_5s'),
        },
        '150': {
            'new_preset': new_points['150'],
            'original_manual': original_points['150'],
            'dec19_matched_zero_pv': None,
            'dec19_note': 'No zero-PV 150 W plateau on 2026-12-19; nearest zero-PV states were Blo 320/66/50 W.',
        },
        '100': {
            'new_preset': new_points['100'],
            'original_manual': original_points['100'],
            'supplemental_blo100_after338': supp_points['054_blo100_after338'],
            'supplemental_blo100_g-100': supp_points['054_blo100_g-100'],
            'dec19_zero_pv_blo66_nearest': dec19.get('blo66_after_trigger_settled_after_5s'),
            'dec19_zero_pv_blo50_nearest': dec19.get('blo50_after_trigger_settled_after_5s'),
            'dec19_pv_supported_blo100': dec19.get('pv_supported_blo100_settled_after_5s'),
            'labor_phase_c_reference': LABOR_PHASE_C_REFERENCE,
        },
    }
    diagnostics = {
        'preset_window': aux_diagnostics(
            preset_bundle, parse_ts('2026-12-22T15:31:08Z'),
            parse_ts('2026-12-22T15:34:10Z')),
        'original_manual_window': aux_diagnostics(
            preset_bundle, parse_ts('2026-12-22T14:45:55Z'),
            parse_ts('2026-12-22T15:03:40Z')),
    }
    path = {
        'new_sequence': ['mode3', 'Gdes -100/Blo 350/Bup 400',
                         'Gdes -100/Blo 150/Bup 400',
                         'Gdes -100/Blo 100/Bup 400'],
        'original_preceding_sequence': [
            'mode3', 'Gdes 0/Blo 166/Bup 400', 'Gdes +103/Blo 166/Bup 400',
            'Gdes -63/Blo 166/Bup 400', 'Gdes -100/Blo 166/Bup 400',
            'Gdes -100/Blo 200/Bup 400',
            'Gdes -100/Blo 350/Bup 400',
            'Gdes -100/Blo 150/Bup 400',
            'Gdes -100/Blo 100/Bup 400', 'Gdes -100/Blo 110/Bup 400'],
        'omitted_preceding_commands_before_350': [
            'Gdes 0/Blo 166/Bup 400', 'Gdes +103/Blo 166/Bup 400',
            'Gdes -63/Blo 166/Bup 400', 'Gdes -100/Blo 166/Bup 400',
            'Gdes -100/Blo 200/Bup 400'],
        'high_blo_350_trigger_retained': True,
        'omitted_preceding_commands_required_for_activation': False,
        'evidence': ('Direct mode3->350 W sequence from clean restored 0/0/0 '
                     're-established 350->150->100 W battery tracking; omitted '
                     'low-branch/Gdes history was not required in this run.'),
        'gdes_post_trigger_unchanged': True,
        'gdes_post_trigger_sensitivity_resolved': False,
        'intermediate_150w_settled_hold_s': preset['stages'][2]['settled_tail_to_next_command_s'],
        'intermediate_150w_total_dwell_s': preset['stages'][2]['command_to_next_command_s'],
        'historical_150w_dwell_s': 434.324,
        'long_intermediate_hold_required_for_100w_point': False,
        'firmware_model_note': (
            'Existing offline DS model (research/models/simulate_ds_passive.py) '
            'shows direct vs after-320 schedule replay converging to the same '
            'steady state under the tested constant synthetic feedback, and '
            'verified clamp equations have negative Gdes pinned at active Blo; '
            'hidden internal flags/channel states remain unobservable.'),
    }
    return {
        'contract': 'ari_charging_preset_physical_execution_analysis_v1',
        'generated_at_utc': fmt_utc(datetime.now(UTC)),
        'read_only': True,
        'note': ('Read-only offline analysis of preserved private evidence; '
                 'no device, gateway, service or production database was contacted. '
                 'Operator-supplied independent Emonio values are documented in '
                 'the research report with timing/boundary limitations, not as '
                 'raw local telemetry.'),
        'evidence': {
            'preset_bundle': verify_bundle_manifest(preset_bundle),
            'supplemental_bundle': (
                verify_bundle_manifest(supp_bundle) if supp_bundle.exists() else None),
            'original_bundles': [
                verify_bundle_manifest(b) for b in original_bundles if b.exists()],
        },
        'preset_execution': preset,
        'new_preset_operating_points': new_points,
        'original_manual_operating_points': original_points,
        'original_manual_state_intervals': orig_state_intervals,
        'supplemental_sessions': supp_sessions,
        'supplemental_operating_points': supp_points,
        'dec19_operating_points': dec19,
        'matched_comparisons': matched,
        'comparison_differences': comparisons,
        'diagnostics': diagnostics,
        'path_dependence': path,
        'labor_phase_c_reference': LABOR_PHASE_C_REFERENCE,
        'classification': classification(preset, original_points,
                                         supp_points, dec19),
    }


def write_outputs(summary: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'summary.json').write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + '\n')
    rows = []
    def emit(label, group, point):
        if not point:
            return
        d = point.get('metrics', {})
        def mv(k):
            v = d.get(k)
            return v.get('mean') if isinstance(v, dict) else None
        rows.append({
            'group': group, 'label': label, 'n_cycles': point.get('n_cycles'),
            'duration_s': point.get('duration_s'),
            'battery_w': mv('battery1_power'),
            'battery_vi_w': mv('battery_v_i_w'),
            'battery_a': mv('battery1_current'),
            'battery_v': mv('battery1_voltage'),
            'inverter_total_w': mv('inverter_active_power_total'),
            'inverter_l1_w': mv('inverter_active_power_l1'),
            'inverter_l2_w': mv('inverter_active_power_l2'),
            'inverter_l3_w': mv('inverter_active_power_l3'),
            'pcc_raw_total_w': mv('pcc_active_power_total'),
            'pcc_l1_w': mv('pcc_active_power_l1'),
            'pcc_l2_w': mv('pcc_active_power_l2'),
            'pcc_l3_w': mv('pcc_active_power_l3'),
            'pcc_current_mean_a': mv('pcc_mean_current_a'),
            'pcc_apparent_vi_va': mv('pcc_apparent_total_vi_va'),
            'pcc_pf_calc_total': mv('pcc_pf_calc_total'),
            'pcc_reactive_reported_var': mv('pcc_reactive_power_total'),
            'load_total_w': mv('load_active_power_total'),
            'system_load_w': mv('active_power_load_system_reported'),
            'pv_total_w': mv('pv_power_w'),
            'dc_bus_v': mv('dc_bus_voltage'),
            'residual_p_w': mv('residual_p_w'),
        })
    sp = summary['preset_execution']['stages']
    for key, idx in (('new_preset_350', 1), ('new_preset_150', 2), ('new_preset_100', 3)):
        st = sp[idx]
        emit(key, 'new_preset', {
            'n_cycles': st['settled_tail']['n_cycles'],
            'duration_s': st['settled_tail']['duration_s'],
            'metrics': st['settled_tail']['metrics']})
    for k, p in summary['original_manual_operating_points'].items():
        emit('original_' + k, 'original_manual', p)
    for k, p in summary['supplemental_operating_points'].items():
        emit('supplemental_' + k, 'supplemental', p)
    for k, p in summary['dec19_operating_points'].items():
        emit('dec19_' + k, 'dec19', p)
    lc = summary['labor_phase_c_reference']
    emit('labor_phase_c_reference', 'labor_reference', {
        'n_cycles': lc['n_cycles'],
        'duration_s': 248.507,
        'metrics': {k: ({'mean': v} if isinstance(v, (int, float)) else v)
                    for k, v in lc.items()
                    if k in (
                        'battery1_power', 'battery_v_i_w', 'battery1_current',
                        'battery1_voltage', 'inverter_active_power_total',
                        'inverter_active_power_l1', 'inverter_active_power_l2',
                        'inverter_active_power_l3', 'pcc_active_power_total',
                        'pcc_active_power_l1', 'pcc_active_power_l2',
                        'pcc_active_power_l3', 'pcc_mean_current_a',
                        'pcc_apparent_total_vi_va', 'pcc_pf_calc_total',
                        'pcc_reactive_power_total', 'load_active_power_total',
                        'active_power_load_system_reported', 'pv_power_w',
                        'dc_bus_voltage', 'residual_p_w')}
    })
    if rows:
        with (out_dir / 'operating_points.csv').open(
                'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    stage_rows = []
    for st in sp:
        stage_rows.append({
            'stage_index': st['stage_index'],
            'stage_id': st['stage_id'],
            'label': st['label'],
            'register_hex': st['expected_register_hex'],
            'raw_words': json.dumps(st['expected_raw_words']),
            'command_audit_id': st['command_audit_id'],
            'command_recorded_at_utc': st['command_recorded_at_utc'],
            'readback_raw_words': json.dumps(st['command_readback_raw_words']),
            'readback_match': st['command_readback_match'],
            'stage_started_at_utc': st['started_at_utc'],
            'stage_completed_at_utc': st['completed_at_utc'],
            'stage_event_duration_s': st['stage_event_duration_s'],
            'command_to_next_command_s': st['command_to_next_command_s'],
            'first_battery_target_s': st['first_battery_target_s'],
            'first_all_metrics_settled_s': st['first_all_metrics_settled_s'],
            'response_stable_cycles': st['response_stable_cycles'],
            'response_verified': st['response_verified'],
            'settled_tail_n': st['settled_tail']['n_cycles'] if st['settled_tail'] else 0,
            'settled_tail_to_next_command_s': st['settled_tail_to_next_command_s'],
        })
    if stage_rows:
        with (out_dir / 'stage_timeline.csv').open(
                'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(stage_rows[0].keys()))
            w.writeheader()
            w.writerows(stage_rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default='.private-evidence')
    ap.add_argument('--preset-bundle', default=None)
    ap.add_argument('--supplemental-bundle', default=None)
    ap.add_argument('--original-bundle', action='append', default=None)
    ap.add_argument('--output-dir', default=None)
    args = ap.parse_args()
    root = Path(args.evidence_root)
    if args.preset_bundle is None:
        args.preset_bundle = str(root / Path(DEFAULT_PRESET_BUNDLE).name)
    if args.supplemental_bundle is None:
        args.supplemental_bundle = str(root / Path(DEFAULT_SUPPLEMENTAL_BUNDLE).name)
    if not args.original_bundle:
        args.original_bundle = [
            str(root / Path(p).name) for p in DEFAULT_ORIGINAL_BUNDLES]
    summary = build_summary(args)
    out_dir = (Path(args.output_dir) if args.output_dir
               else root / 'research-analysis-output' / 'ari-charging-preset')
    write_outputs(summary, out_dir)
    pe = summary['preset_execution']
    print(json.dumps({
        'out_dir': str(out_dir),
        'preset_outcome': pe['outcome'],
        'stages_completed': pe['stages_completed'],
        'preset_total_duration_s': pe['preset_total_duration_s'],
        'evidence_verified': {
            'preset': (summary['evidence']['preset_bundle'] or {}).get('verified')},
        'classification': {
            k: (v.get('result_reported_telemetry',
                      v.get('result_reported_registers',
                        v.get('achieved', v.get('result'))))
                if isinstance(v, dict) else v)
            for k, v in summary['classification'].items()},
    }, indent=2))


if __name__ == '__main__':
    main()
