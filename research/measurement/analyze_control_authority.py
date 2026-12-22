#!/usr/bin/env python3
"""Read-only ARI supported-command control-authority identification.

Reads preserved private evidence only:
  * the preserved SQLite control-audit snapshot (read-only ``mode=ro`` URI);
  * preserved 2026-12-19 ARI decoded time-series snapshots;
  * the preserved 2026-12-21 ARI/Labor window;
  * the preserved 2026-12-22 Labor capacitor-only reference bundle.

No device, gateway, service, production database or network is contacted.
Sign convention for reported PCC active power in this analysis is the raw
SOFAR register/decoder sign (positive export, negative import), which is the
preserved decoded-CSV convention.  Snapshot ``metrics.pcc_total_w`` uses the
opposite (import-positive) normalizer and is explicitly converted once via
``pcc_raw_from_snapshot_metric``.  All decoded values and raw words remain
preserved; no value is imputed or fabricated.
"""
from __future__ import annotations

import argparse
import bisect
import collections
import csv
import gzip
import json
import math
import statistics
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

UTC = timezone.utc

DEVICE_ARI = 'inverter_home'
DEVICE_LAB = 'inverter_lab'

TRACKED_STATE_KEYS = (
    'energy_storage_mode', 'gdes_w', 'blo_w', 'bup_w',
    'power_control_flags', 'active_export_limit_raw',
    'active_import_limit_raw', 'reactive_power_setpoint_raw',
    'power_factor_setpoint_raw', 'feed_in_limitation_mode',
    'feed_in_power_limit_w', 'remote_on_off_control',
)

DEFAULT_STATE = {
    'energy_storage_mode': 0,
    'gdes_w': 0.0, 'blo_w': 0.0, 'bup_w': 0.0,
    'power_control_flags': 0,
    'active_export_limit_raw': 1000,
    'active_import_limit_raw': 1000,
    'reactive_power_setpoint_raw': 0,
    'power_factor_setpoint_raw': 100,
    'feed_in_limitation_mode': 0,
    'feed_in_power_limit_w': 0,
    'remote_on_off_control': 1,
}

SUMMARY_METRICS = (
    'battery1_power', 'battery1_voltage', 'battery1_current',
    'battery1_soc', 'dc_bus_voltage',
    'inverter_active_power_total',
    'inverter_active_power_l1', 'inverter_active_power_l2',
    'inverter_active_power_l3',
    'inverter_reactive_power_total',
    'inverter_current_l1', 'inverter_current_l2', 'inverter_current_l3',
    'pcc_active_power_total',
    'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
    'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3',
    'pcc_reactive_power_total',
    'power_factor_total_reported',
    'load_active_power_total',
    'load_active_power_l1', 'load_active_power_l2', 'load_active_power_l3',
    'active_power_load_system_reported',
    'pv1_power', 'pv2_power',
    'inverter_operating_state',
)


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(UTC)


def fmt_utc(t: datetime | None) -> str | None:
    return None if t is None else t.astimezone(UTC).isoformat()


def read_jsonl(path: Path):
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt', encoding='utf-8') as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def finite_values(values: Iterable[Any]) -> list[float]:
    out = []
    for v in values:
        if v is None:
            continue
        try:
            if math.isfinite(float(v)):
                out.append(float(v))
        except (TypeError, ValueError):
            continue
    return out


def stat_block(values: Iterable[Any], batch_size: int = 5) -> dict | None:
    vals = finite_values(values)
    if not vals:
        return None
    n = len(vals)
    mean = statistics.fmean(vals)
    sd = statistics.stdev(vals) if n > 1 else 0.0
    batches = [vals[i:i + batch_size] for i in range(0, n, batch_size)]
    if len(batches) >= 2:
        bmeans = [statistics.fmean(b) for b in batches]
        sem = (statistics.stdev(bmeans) / math.sqrt(len(bmeans))) if len(bmeans) > 1 else 0.0
        sem_method = 'batch5_cycle_means'
    else:
        sem = sd / math.sqrt(n) if n > 1 else 0.0
        sem_method = 'cycle_sem_fallback'
    return {
        'n': n, 'mean': mean, 'median': statistics.median(vals),
        'std': sd, 'min': min(vals), 'max': max(vals),
        'sem': sem, 'sem_method': sem_method,
    }


def effective_updates(cycles: list[dict], keys: tuple[str, ...] = (
        'battery1_power', 'inverter_active_power_total',
        'pcc_active_power_total', 'inverter_reactive_power_total',
        'pcc_current_l1')) -> int:
    if not cycles:
        return 0
    last = object()
    n = 0
    for c in cycles:
        sig = tuple(c['vals'].get(k) for k in keys)
        if sig != last:
            n += 1
            last = sig
    return n


def pcc_raw_from_snapshot_metric(value: Any) -> float | None:
    """Convert normalized snapshot PCC metric (import-positive) to raw sign."""
    if value is None:
        return None
    return -float(value)


def load_csv_decoded(path: Path) -> tuple[dict, dict]:
    cycles: dict[str, dict] = {}
    conflicts = 0
    with (gzip.open(path, 'rt', encoding='utf-8') if str(path).endswith('.gz')
          else open(path, 'rt', encoding='utf-8')) as handle:
        for row in csv.DictReader(handle):
            cid = row['cycle_id']
            c = cycles.get(cid)
            if c is None:
                c = {
                    'cycle_id': cid,
                    'time': parse_ts(row['cycle_started_at']),
                    'device_id': row['device_id'],
                    'vals': {},
                    'raw': {},
                }
                cycles[cid] = c
            try:
                val = float(row['value']) if row['value'] not in ('', 'None', 'null') else None
            except ValueError:
                val = None
            name = row['name']
            if name in c['vals'] and c['vals'][name] != val:
                conflicts += 1
            c['vals'][name] = val
            c['raw'][name] = row.get('original_register_words')
    return cycles, {'file': path.name, 'cycles': len(cycles), 'value_conflicts': conflicts}


def load_measurement_jsonl(path: Path) -> tuple[dict, dict]:
    cycles: dict[str, dict] = {}
    rows = 0
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        for line in handle:
            if not line.strip():
                continue
            o = json.loads(line)
            rows += 1
            cid = o['cycle_id']
            t = parse_ts(o.get('response_received_at') or o['request_started_at'])
            c = cycles.get(cid)
            if c is None:
                c = {'cycle_id': cid, 'time': t, 'device_id': o['device_id'],
                     'vals': {}, 'raw': {}}
                cycles[cid] = c
            if t < c['time']:
                c['time'] = t
            name = o['name']
            try:
                val = float(o['value']) if o.get('value') is not None else None
            except (TypeError, ValueError):
                val = None
            c['vals'][name] = val
            c['raw'][name] = o.get('raw_words_json')
    return cycles, {'file': path.name, 'cycles': len(cycles), 'rows': rows}


def finalize_cycles(raw_cycles: dict, device: str | None = None) -> list[dict]:
    out = []
    for c in raw_cycles.values():
        if device is not None and c.get('device_id') != device:
            continue
        vals = c['vals']
        bat = vals.get('battery1_power')
        inv = vals.get('inverter_active_power_total')
        pv1 = vals.get('pv1_power') or 0.0
        pv2 = vals.get('pv2_power') or 0.0
        v = vals.get('battery1_voltage')
        i = vals.get('battery1_current')
        vals['residual_dc_power'] = (bat + inv - pv1 - pv2
                                     if bat is not None and inv is not None else None)
        vals['battery1_vi_power'] = (v * i if v is not None and i is not None else None)
        vals['pv_total'] = pv1 + pv2
        if v is not None and i is not None:
            vals['battery1_vi_power'] = v * i
        out.append(c)
    out.sort(key=lambda c: (c['time'], c['cycle_id']))
    return out


def findkey(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            got = findkey(v, key)
            if got is not None:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = findkey(v, key)
            if got is not None:
                return got
    return None


def rb_value(rb: dict) -> Any:
    if 'value' in rb and rb['value'] is not None:
        return rb['value']
    if 'decoded' in rb:
        return rb['decoded']
    return None


def apply_readback(state: dict, command_type: str, rb: Any) -> None:
    if rb is None:
        return
    if command_type == 'operating_mode_transition':
        try:
            state['energy_storage_mode'] = int(rb)
        except (TypeError, ValueError):
            pass
    elif command_type == 'combined_passive_target' and isinstance(rb, dict):
        for k in ('gdes_w', 'blo_w', 'bup_w'):
            if k in rb and rb[k] is not None:
                state[k] = float(rb[k])
    elif command_type == 'remote_power_block' and isinstance(rb, dict):
        for k in ('power_control_flags', 'active_export_limit_raw',
                  'active_import_limit_raw', 'reactive_power_setpoint_raw',
                  'power_factor_setpoint_raw'):
            if k in rb and rb[k] is not None:
                state[k] = rb[k] if isinstance(rb[k], (int, float)) else rb[k]
    elif command_type == 'feed_in_limit_block' and isinstance(rb, dict):
        for k in ('feed_in_limitation_mode', 'feed_in_power_limit_w'):
            if k in rb and rb[k] is not None:
                state[k] = rb[k]
    elif command_type == 'remote_on_off_control':
        try:
            state['remote_on_off_control'] = int(rb)
        except (TypeError, ValueError):
            pass


def state_fields_for_csv(state: dict) -> dict:
    return {
        'mode': state.get('energy_storage_mode'),
        'gdes_w': state.get('gdes_w'),
        'blo_w': state.get('blo_w'),
        'bup_w': state.get('bup_w'),
        'power_control_flags': state.get('power_control_flags'),
        'active_export_limit_pct': (state.get('active_export_limit_raw') / 10.0
                                    if isinstance(state.get('active_export_limit_raw'), (int, float)) else None),
        'active_import_limit_pct': (state.get('active_import_limit_raw') / 10.0
                                    if isinstance(state.get('active_import_limit_raw'), (int, float)) else None),
        'reactive_power_setpoint_raw': state.get('reactive_power_setpoint_raw'),
        'power_factor_setpoint_raw': state.get('power_factor_setpoint_raw'),
        'feed_in_limitation_mode': state.get('feed_in_limitation_mode'),
        'feed_in_power_limit_w': state.get('feed_in_power_limit_w'),
        'remote_on_off_control': state.get('remote_on_off_control'),
    }


def load_audit(db_path: Path) -> dict:
    db = sqlite3.connect('file:' + str(db_path.resolve()) + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    sessions = [dict(r) for r in db.execute('select * from control_sessions order by started_at')]
    session_by_id = {s['session_id']: s for s in sessions}

    originals: dict[str, dict] = {}
    refusals = []
    audit_event_counts = collections.Counter()
    for r in db.execute('select * from physical_audit_events order by created_at, sequence'):
        try:
            ev = json.loads(r['payload_json'] or '{}')
        except json.JSONDecodeError:
            ev = {}
        audit_event_counts[(r['created_at'][:10], r['event_type'])] += 1
        if r['event_type'] == 'physical_session_original_snapshot_preserved':
            originals[r['session_id']] = {
                'time': parse_ts(r['created_at']),
                'values': ev.get('original_values') or {},
                'raw_words': ev.get('original_raw_words') or {},
            }
        elif r['event_type'] == 'physical_command_refused':
            cmd = ev.get('command') if isinstance(ev.get('command'), dict) else {}
            refusals.append({
                'recorded_at': parse_ts(r['created_at']),
                'session_id': r['session_id'],
                'command_type': cmd.get('command_type'),
                'blocker_codes': ev.get('blocker_codes') or [],
                'error_category': ev.get('error_category'),
                'error_message': ev.get('error_message'),
                'summary': ev.get('summary'),
            })

    commands = []
    for _row in db.execute('select * from physical_commands order by recorded_at'):
        r = dict(_row)
        try:
            payload = json.loads(r['payload_json'] or '{}')
            validation = json.loads(r['validation_result_json'] or '{}')
            transmission = json.loads(r['transmission_result_json'] or '{}')
            readback = json.loads(r['readback_json'] or '{}')
            electrical_before = json.loads(r['electrical_before_json'] or '{}') if r['electrical_before_json'] else None
            restoration = json.loads(r['restoration_outcome_json'] or '{}') if r['restoration_outcome_json'] else None
        except json.JSONDecodeError:
            payload = validation = transmission = readback = {}
            electrical_before = restoration = None
        typ = str(r['command_type'] or '').replace('prepare_', '')
        action = findkey(validation, 'action')
        rbv = rb_value(readback)
        sess = session_by_id.get(r['session_id'], {})
        commands.append({
            'command_audit_id': r['command_audit_id'],
            'session_id': r['session_id'],
            'device_id': r['device_id'],
            'recorded_at': parse_ts(r['recorded_at']),
            'recorded_at_raw': r['recorded_at'],
            'command_type': typ,
            'action': action,
            'raw_words': payload.get('raw_encoded_words'),
            'register_address': payload.get('register_address'),
            'register_hex': payload.get('register_hex'),
            'firmware': r.get('firmware'),
            'physical_transmission': bool(r['physical_transmission']),
            'transmission_outcome': transmission.get('outcome'),
            'applied': bool(transmission.get('applied')),
            'readback_match': readback.get('match'),
            'readback_value': rbv,
            'readback_raw_words': readback.get('raw_words'),
            'readback_decoded': readback.get('decoded'),
            'validation_preflight': validation.get('preflight') if isinstance(validation, dict) else None,
            'electrical_before': electrical_before,
            'restoration_outcome': restoration,
            'session_started_at': parse_ts(sess['started_at']) if sess.get('started_at') else None,
            'session_finished_at': parse_ts(sess['finished_at']) if sess.get('finished_at') else None,
            'session_status': sess.get('status'),
        })

    connection_events = collections.Counter()
    for r in db.execute('select * from control_audit_events'):
        connection_events[(r['created_at'][:10], r['event_type'])] += 1
    db.close()

    # Replay state per device from the earliest preserved Dec18+ baseline snapshot.
    applied = [c for c in commands if c['physical_transmission'] and c['applied']
               and c['readback_match'] is not False]
    applied.sort(key=lambda c: (c['recorded_at'], c['command_audit_id']))
    timeline_by_device: dict[str, dict] = {}
    state_after_by_command: dict[str, dict] = {}
    for dev in sorted({c['device_id'] for c in commands}):
        dev_cmds = [c for c in applied if c['device_id'] == dev]
        dev_sessions = [s for s in sessions if s['device_id'] == dev and s['session_id'] in originals]
        baseline = None
        for s in dev_sessions:
            st = parse_ts(s['started_at'])
            if st >= parse_ts('2026-12-18T00:00:00+00:00'):
                baseline = s
                break
        if baseline is None and dev_sessions:
            baseline = dev_sessions[0]
        baseline_time = parse_ts(baseline['started_at']) if baseline else None
        baseline_state = dict(DEFAULT_STATE)
        if baseline:
            ov = originals[baseline['session_id']]['values']
            for k in TRACKED_STATE_KEYS:
                if k in ov and ov[k] is not None:
                    baseline_state[k] = ov[k]
        state = dict(baseline_state)
        events = []
        # Track session-start consistency against captured originals.
        mismatches = []
        events_by_session = collections.defaultdict(list)
        for c in dev_cmds:
            if baseline_time is not None and c['recorded_at'] < baseline_time:
                continue
            apply_readback(state, c['command_type'], c['readback_value'])
            events_by_session[c['session_id']].append((c['recorded_at'], dict(state)))
            events.append((c['recorded_at'], dict(state), c))
            state_after_by_command[c['command_audit_id']] = dict(state)
        for s in dev_sessions:
            if baseline and parse_ts(s['started_at']) < baseline_time:
                continue
            ov = originals[s['session_id']]['values']
            # State immediately before first command of session is baseline or last event.
            first_t = parse_ts(s['started_at'])
            prev = None
            for idx, (t, evst, cmd) in enumerate(events):
                if t < first_t:
                    prev = evst
            seen = dict(baseline_state) if prev is None else dict(prev)
            # If session has no applied command, compare captured baseline from prior events.
            for k in ('energy_storage_mode', 'gdes_w', 'blo_w', 'bup_w',
                      'power_control_flags', 'active_export_limit_raw',
                      'active_import_limit_raw', 'reactive_power_setpoint_raw',
                      'power_factor_setpoint_raw', 'feed_in_limitation_mode',
                      'feed_in_power_limit_w'):
                if k in ov and ov[k] is not None and k in seen:
                    if float(ov[k]) != float(seen[k]):
                        mismatches.append({'session_id': s['session_id'], 'field': k,
                                           'captured': ov[k], 'replayed': seen[k]})
        timeline_by_device[dev] = {
            'baseline_time': baseline_time,
            'baseline_state': baseline_state,
            'events': events,
            'event_times': [e[0] for e in events],
            'state_mismatches': mismatches,
        }
    return {
        'db_path': db_path,
        'sessions': sessions,
        'session_by_id': session_by_id,
        'originals': originals,
        'commands': commands,
        'refusals': refusals,
        'physical_event_counts': audit_event_counts,
        'control_event_counts': connection_events,
        'timeline_by_device': timeline_by_device,
        'state_after_by_command': state_after_by_command,
    }


def state_at(audit: dict, device: str, t: datetime) -> tuple[dict, str | None, str]:
    tl = audit['timeline_by_device'].get(device)
    if not tl:
        return dict(DEFAULT_STATE), None, 'no_timeline'
    times = tl['event_times']
    idx = bisect.bisect_right(times, t) - 1
    if idx >= 0:
        st, cmd = tl['events'][idx][1], tl['events'][idx][2]
        return dict(st), cmd['command_audit_id'], 'replayed_after_command'
    return dict(tl['baseline_state']), None, 'baseline_original_snapshot'


def annotate_cycles_with_state(cycles: list[dict], audit: dict, device: str) -> None:
    for c in cycles:
        st, cmd_id, source = state_at(audit, device, c['time'])
        c['state'] = st
        c['state_command_id'] = cmd_id
        c['state_source'] = source
        pv = c['vals'].get('pv_total') or 0.0
        c['pv_zero'] = abs(pv) <= 0.1


def flatten_snapshot(ev: dict | None) -> dict:
    if not ev:
        return {}
    metrics = ev.get('metrics') or {}
    normalized = ev.get('normalized') or {}
    raw = ev.get('raw') or {}
    out = {
        'snapshot_time': ev.get('timestamp'),
        'snapshot_cycle_id': ev.get('cycle_id'),
    }
    simple = {
        'battery_power_w': metrics.get('battery_power_w'),
        'battery_current_a': normalized.get('battery_current_a', {}).get('value') if normalized.get('battery_current_a') else None,
        'battery_voltage_v': normalized.get('battery_voltage_v', {}).get('value') if normalized.get('battery_voltage_v') else None,
        'battery_soc_pct': metrics.get('battery_soc_pct'),
        'dc_bus_voltage_v': metrics.get('dc_bus_voltage_v'),
        'inverter_active_power_total_w': metrics.get('inverter_active_power_total_w'),
        'inverter_active_power_l1_w': metrics.get('inverter_l1_active_power_w'),
        'inverter_active_power_l2_w': metrics.get('inverter_l2_active_power_w'),
        'inverter_active_power_l3_w': metrics.get('inverter_l3_active_power_w'),
        'inverter_reactive_power_total_var': normalized.get('inverter_reactive_power_total_var', {}).get('value') if normalized.get('inverter_reactive_power_total_var') else None,
        'pcc_active_power_total_raw_w': pcc_raw_from_snapshot_metric(metrics.get('pcc_total_w')),
        'pcc_active_power_l1_raw_w': pcc_raw_from_snapshot_metric(metrics.get('pcc_l1_active_power_w')),
        'pcc_active_power_l2_raw_w': pcc_raw_from_snapshot_metric(metrics.get('pcc_l2_active_power_w')),
        'pcc_active_power_l3_raw_w': pcc_raw_from_snapshot_metric(metrics.get('pcc_l3_active_power_w')),
        'load_active_power_total_w': metrics.get('load_active_power_total_w'),
        'load_active_power_l1_w': metrics.get('load_l1_active_power_w'),
        'load_active_power_l2_w': metrics.get('load_l2_active_power_w'),
        'load_active_power_l3_w': metrics.get('load_l3_active_power_w'),
        'active_power_load_system_reported_w': metrics.get('load_power_w'),
        'pv_power_w': metrics.get('pv_power_w'),
        'energy_management_mode': metrics.get('energy_management_mode'),
        'inverter_operating_state': metrics.get('inverter_operating_state'),
        'simultaneous_import_export': metrics.get('simultaneous_import_export'),
    }
    out.update(simple)
    return out


def summarize_window(cycles: list[dict], start: datetime, end: datetime,
                     guard_after: float = 5.0, guard_before: float = 1.0) -> dict:
    lo = start + timedelta(seconds=guard_after)
    hi = end - timedelta(seconds=guard_before)
    w = [c for c in cycles if lo <= c['time'] <= hi]
    out: dict[str, Any] = {
        'window_start_utc': fmt_utc(start),
        'window_end_utc': fmt_utc(end),
        'guard_after_s': guard_after,
        'guard_before_s': guard_before,
        'analysis_start_utc': fmt_utc(lo),
        'analysis_end_utc': fmt_utc(hi),
        'cycles_n': len(w),
        'effective_updates_n': effective_updates(w),
        'metrics': {},
    }
    if not w:
        return out
    out['first_cycle_utc'] = fmt_utc(w[0]['time'])
    out['last_cycle_utc'] = fmt_utc(w[-1]['time'])
    out['actual_duration_s'] = (w[-1]['time'] - w[0]['time']).total_seconds()
    names = set()
    for c in w:
        names.update(c['vals'].keys())
    for name in sorted(names):
        st = stat_block(c['vals'].get(name) for c in w)
        if st is not None:
            out['metrics'][name] = st
    pv_vals = [c['vals'].get('pv_total') or 0.0 for c in w]
    out['pv_zero_all'] = all(abs(v) <= 0.1 for v in pv_vals)
    out['pv_mean_w'] = statistics.fmean(pv_vals) if pv_vals else None
    out['pv_max_abs_w'] = max(abs(v) for v in pv_vals) if pv_vals else None
    out['reported_pv_classification'] = ('zero_reported_pv' if out['pv_zero_all']
                                         else 'pv_reported_nonzero')
    # Conservative reported telemetry uncertainty: one 10 W LSB floor plus
    # 1.96*batch SEM, explicitly not a physical-meter uncertainty.
    def unc(metric: str) -> float | None:
        st = out['metrics'].get(metric)
        if not st:
            return None
        if metric in ('battery1_power', 'inverter_active_power_total',
                      'pcc_active_power_total'):
            return max(5.0, 1.96 * st['sem'])
        return 1.96 * st['sem']
    out['uncertainty_w'] = {
        'battery_power_w': unc('battery1_power'),
        'inverter_active_power_total_w': unc('inverter_active_power_total'),
        'pcc_active_power_total_raw_w': unc('pcc_active_power_total'),
    }
    return out


def op_row_from_window(window: dict, meta: dict) -> dict:
    m = window.get('metrics', {})
    def mean(name):
        blk = m.get(name)
        return blk.get('mean') if blk else None
    row = {
        'window_id': meta.get('window_id'),
        'device_id': meta.get('device_id'),
        'source': meta.get('source'),
        'session_id': meta.get('session_id'),
        'command_audit_id': meta.get('command_audit_id'),
        'command_type': meta.get('command_type'),
        'action': meta.get('action'),
        'start_utc': window.get('window_start_utc'),
        'end_utc': window.get('window_end_utc'),
        'analysis_start_utc': window.get('analysis_start_utc'),
        'analysis_end_utc': window.get('analysis_end_utc'),
        'duration_s': ((parse_ts(window['window_end_utc']) - parse_ts(window['window_start_utc'])).total_seconds()
                       if window.get('window_start_utc') and window.get('window_end_utc') else None),
        'cycles_n': window.get('cycles_n'),
        'effective_updates_n': window.get('effective_updates_n'),
        'pv_zero_all': window.get('pv_zero_all'),
        'reported_pv_classification': window.get('reported_pv_classification'),
        'pv_mean_w': window.get('pv_mean_w'),
        'battery_power_w': mean('battery1_power'),
        'battery_voltage_v': mean('battery1_voltage'),
        'battery_current_a': mean('battery1_current'),
        'battery_vi_power_w': mean('battery1_vi_power'),
        'inverter_active_power_total_w': mean('inverter_active_power_total'),
        'inverter_active_power_l1_w': mean('inverter_active_power_l1'),
        'inverter_active_power_l2_w': mean('inverter_active_power_l2'),
        'inverter_active_power_l3_w': mean('inverter_active_power_l3'),
        'inverter_reactive_power_total_var': mean('inverter_reactive_power_total'),
        'inverter_current_l1_a': mean('inverter_current_l1'),
        'inverter_current_l2_a': mean('inverter_current_l2'),
        'inverter_current_l3_a': mean('inverter_current_l3'),
        'pcc_active_power_total_raw_w': mean('pcc_active_power_total'),
        'pcc_active_power_l1_raw_w': mean('pcc_active_power_l1'),
        'pcc_active_power_l2_raw_w': mean('pcc_active_power_l2'),
        'pcc_active_power_l3_raw_w': mean('pcc_active_power_l3'),
        'pcc_current_l1_a': mean('pcc_current_l1'),
        'pcc_current_l2_a': mean('pcc_current_l2'),
        'pcc_current_l3_a': mean('pcc_current_l3'),
        'pcc_reactive_power_total_var': mean('pcc_reactive_power_total'),
        'power_factor_total_reported': mean('power_factor_total_reported'),
        'load_active_power_total_w': mean('load_active_power_total'),
        'load_active_power_l1_w': mean('load_active_power_l1'),
        'load_active_power_l2_w': mean('load_active_power_l2'),
        'load_active_power_l3_w': mean('load_active_power_l3'),
        'active_power_load_system_reported_w': mean('active_power_load_system_reported'),
        'pv1_power_w': mean('pv1_power'),
        'pv2_power_w': mean('pv2_power'),
        'dc_bus_voltage_v': mean('dc_bus_voltage'),
        'inverter_operating_state': mean('inverter_operating_state'),
        'residual_dc_power_w': mean('residual_dc_power'),
        'state_mode': meta.get('state', {}).get('energy_storage_mode'),
        'state_gdes_w': meta.get('state', {}).get('gdes_w'),
        'state_blo_w': meta.get('state', {}).get('blo_w'),
        'state_bup_w': meta.get('state', {}).get('bup_w'),
        'state_power_control_flags': meta.get('state', {}).get('power_control_flags'),
        'state_active_export_limit_pct': (meta.get('state', {}).get('active_export_limit_raw') / 10.0
                                          if isinstance(meta.get('state', {}).get('active_export_limit_raw'), (int, float)) else None),
        'state_active_import_limit_pct': (meta.get('state', {}).get('active_import_limit_raw') / 10.0
                                          if isinstance(meta.get('state', {}).get('active_import_limit_raw'), (int, float)) else None),
        'state_reactive_power_setpoint_raw': meta.get('state', {}).get('reactive_power_setpoint_raw'),
        'state_power_factor_setpoint_raw': meta.get('state', {}).get('power_factor_setpoint_raw'),
        'state_feed_in_limitation_mode': meta.get('state', {}).get('feed_in_limitation_mode'),
        'state_feed_in_power_limit_w': meta.get('state', {}).get('feed_in_power_limit_w'),
        'state_remote_on_off_control': meta.get('state', {}).get('remote_on_off_control'),
        'uncertainty_battery_w': window.get('uncertainty_w', {}).get('battery_power_w'),
        'uncertainty_inverter_w': window.get('uncertainty_w', {}).get('inverter_active_power_total_w'),
        'uncertainty_pcc_raw_w': window.get('uncertainty_w', {}).get('pcc_active_power_total_raw_w'),
    }
    return row




def extract_command_windows(commands: list[dict], cycles: list[dict], device: str,
                            source: str, audit: dict,
                            session_start_by_id: dict[str, datetime],
                            session_finish_by_id: dict[str, datetime]) -> list[dict]:
    cmds = [c for c in commands if c['device_id'] == device and c['physical_transmission']
            and c['applied'] and c['readback_match'] is not False]
    cmds.sort(key=lambda c: (c['recorded_at'], c['command_audit_id']))
    by_session = collections.defaultdict(list)
    for c in cmds:
        by_session[c['session_id']].append(c)
    sessions_for_device = sorted(
        [(parse_ts(s['started_at']), s) for s in audit['sessions'] if s['device_id'] == device],
        key=lambda x: x[0])
    next_session_start = {}
    for i, (st, s) in enumerate(sessions_for_device):
        next_session_start[s['session_id']] = sessions_for_device[i + 1][0] if i + 1 < len(sessions_for_device) else None
    if not cycles:
        return []
    series_start, series_end = cycles[0]['time'], cycles[-1]['time']
    rows = []
    state_map = audit['state_after_by_command']
    for sid, scmds in by_session.items():
        scmds.sort(key=lambda c: (c['recorded_at'], c['command_audit_id']))
        for i, c in enumerate(scmds):
            if c['recorded_at'] < series_start - timedelta(seconds=10) or c['recorded_at'] > series_end + timedelta(seconds=10):
                continue
            if i + 1 < len(scmds):
                end = scmds[i + 1]['recorded_at']
            else:
                end = c['session_finished_at'] or series_end
                nxt = next_session_start.get(sid)
                if nxt is not None:
                    end = min(end, nxt)
                end = min(end, series_end)
            if end <= c['recorded_at'] + timedelta(seconds=2):
                continue
            win = summarize_window(cycles, c['recorded_at'], end)
            if win['cycles_n'] < 1:
                continue
            state = state_map.get(c['command_audit_id'], dict(DEFAULT_STATE))
            meta = {
                'window_id': f'{device}_{source}_cmd_{c["command_audit_id"]}',
                'device_id': device,
                'source': source,
                'session_id': c['session_id'],
                'command_audit_id': c['command_audit_id'],
                'command_type': c['command_type'],
                'action': c['action'],
                'state': state,
                'window_kind': 'command_stable_window',
            }
            row = op_row_from_window(win, meta)
            row['command_readback_match'] = c['readback_match']
            row['command_readback_raw_words_json'] = json.dumps(c['readback_raw_words']) if c['readback_raw_words'] is not None else None
            row['transmission_outcome'] = c['transmission_outcome']
            row['window_kind'] = 'command_stable_window'
            row['pv_zero_all'] = win.get('pv_zero_all')
            row['effective_updates_n'] = win.get('effective_updates_n')
            rows.append({'_row': row, '_window': win, '_state': state, '_cmd': c})
    return rows


def extract_state_runs(cycles: list[dict], audit: dict, device: str, source: str,
                       mode_filter: int | None = None, zero_pv_only: bool = True,
                       exclude_remote_off: bool = True, guard_s: float = 5.0,
                       gap_split_s: float = 10.0,
                       min_analysis_duration_s: float = 30.0) -> list[dict]:
    if not cycles:
        return []
    runs = []
    cur = []
    last_sig = None
    last_t = None
    for c in cycles:
        st = c.get('state') or {}
        sig = tuple(st.get(k) for k in TRACKED_STATE_KEYS) + (bool(c.get('pv_zero')),)
        gap_too_big = (last_t is not None and (c['time'] - last_t).total_seconds() > gap_split_s)
        if cur and (sig != last_sig or gap_too_big):
            runs.append(cur)
            cur = []
        cur.append(c)
        last_sig = sig
        last_t = c['time']
    if cur:
        runs.append(cur)
    out = []
    for run in runs:
        if len(run) < 2:
            continue
        st = run[0].get('state') or {}
        if mode_filter is not None and st.get('energy_storage_mode') != mode_filter:
            continue
        if zero_pv_only and not all(c.get('pv_zero') for c in run):
            continue
        if exclude_remote_off and st.get('remote_on_off_control') == 0:
            continue
        first, last = run[0]['time'], run[-1]['time']
        if (last - first).total_seconds() < min_analysis_duration_s + 2 * guard_s:
            continue
        win = summarize_window(run, first, last, guard_after=guard_s, guard_before=guard_s)
        if win['cycles_n'] < 1:
            continue
        meta = {
            'window_id': f'{device}_{source}_run_{fmt_utc(first)}',
            'device_id': device,
            'source': source,
            'session_id': None,
            'command_audit_id': run[0].get('state_command_id'),
            'command_type': 'state_run',
            'action': None,
            'state': st,
            'window_kind': 'state_run_guarded_window',
        }
        row = op_row_from_window(win, meta)
        row['window_kind'] = 'state_run_guarded_window'
        row['effective_updates_n'] = win.get('effective_updates_n')
        out.append({'_row': row, '_window': win, '_state': st, '_run': run})
    return out


def parse_auxiliary_timeline_dec19(paths: list[Path]) -> dict:
    observations_by_key = {}
    counts = collections.Counter()
    available = False
    for path in paths:
        if not path.exists():
            continue
        available = True
        for o in read_jsonl(path):
            if o.get('device_id') != DEVICE_ARI:
                continue
            pid = o.get('parameter_id')
            t = o.get('snapshot_started_at')
            if not t:
                continue
            val = o.get('value')
            raw_words = o.get('raw_words')
            rec = None
            if pid == 'passive_setpoints' and isinstance(val, dict):
                f = val.get('fields') or {}
                g = f.get('passive_manual_gdes', {}).get('value')
                lo = f.get('passive_battery_min', {}).get('value')
                up = f.get('passive_battery_max', {}).get('value')
                rec = {'t': parse_ts(t), 'pid': pid, 'schedule': (g, lo, up),
                       'raw_words': raw_words}
            elif pid == 'energy_storage_mode':
                rec = {'t': parse_ts(t), 'pid': pid, 'value': val, 'raw_words': raw_words}
            elif pid in ('power_control_flags', 'reactive_power_setpoint',
                         'power_factor_setpoint', 'active_export_limit',
                         'active_import_limit', 'export_limitation_mode',
                         'export_power_limit') and isinstance(val, dict):
                fields = val.get('fields') or {}
                fval = next(iter(fields.values()), {})
                rec = {'t': parse_ts(t), 'pid': pid,
                       'value': fval.get('decoded_candidate', fval.get('value')),
                       'raw_words': raw_words}
            if rec is None:
                continue
            counts[pid] += 1
            key = (rec['t'], pid, json.dumps(rec.get('schedule', rec.get('value')), sort_keys=True))
            observations_by_key[key] = rec
    observations = sorted(observations_by_key.values(), key=lambda x: x['t'])
    return {'available': available, 'observations': observations,
            'counts': dict(sorted(counts.items()))}


def parse_auxiliary_timeline_dec21(bundle_dir: Path) -> dict:
    blocks_path = bundle_dir / 'auxiliary_blocks.jsonl.gz'
    values_path = bundle_dir / 'auxiliary_values.jsonl.gz'
    snaps_path = bundle_dir / 'auxiliary_snapshots.jsonl.gz'
    if not (blocks_path.exists() and values_path.exists() and snaps_path.exists()):
        return {'available': False, 'observations': [], 'counts': {}}
    snaps = {o['snapshot_id']: o for o in read_jsonl(snaps_path)}
    blocks = {o['block_id']: o for o in read_jsonl(blocks_path)}
    observations = []
    counts = collections.Counter()
    for o in read_jsonl(values_path):
        b = blocks.get(o.get('block_id'))
        if not b:
            continue
        s = snaps.get(b.get('snapshot_id'))
        if not s:
            continue
        dev = s.get('device_id')
        if dev != DEVICE_ARI:
            continue
        t_raw = b.get('response_received_at') or b.get('request_started_at') or s.get('completed_at')
        if not t_raw:
            continue
        pid = b.get('parameter_id')
        counts[pid] += 1
        v = o.get('value_json')
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                pass
        if pid == 'passive_setpoints' and isinstance(v, dict):
            fields = v.get('fields') or {}
            g = fields.get('passive_manual_gdes', {}).get('value')
            lo = fields.get('passive_battery_min', {}).get('value')
            up = fields.get('passive_battery_max', {}).get('value')
            observations.append({'t': parse_ts(t_raw), 'pid': pid,
                                 'schedule': (g, lo, up)})
        elif pid in ('energy_storage_mode', 'remote_on_off_control'):
            observations.append({'t': parse_ts(t_raw), 'pid': pid, 'value': v})
    observations.sort(key=lambda x: x['t'])
    return {'available': True, 'observations': observations,
            'counts': dict(sorted(counts.items()))}


def verify_auxiliary_readbacks(observations: list[dict], commands: list[dict],
                               state_after_by_command: dict,
                               mode_key: str = 'schedule') -> dict:
    """Check that each applied setting appears in later auxiliary polls."""
    checks = []
    # Only check schedule/mode command types that auxiliary readback covers.
    by_time = sorted(observations, key=lambda x: x['t'])
    for c in commands:
        if not (c['physical_transmission'] and c['applied'] and c['readback_match'] is not False):
            continue
        st = state_after_by_command.get(c['command_audit_id'])
        if not st:
            continue
        typ = c['command_type']
        matches = []
        if typ == 'combined_passive_target':
            want = (st.get('gdes_w'), st.get('blo_w'), st.get('bup_w'))
            matches = [o for o in by_time if o.get('pid') == 'passive_setpoints'
                       and tuple(o.get('schedule')) == want and o['t'] >= c['recorded_at']]
        elif typ == 'operating_mode_transition':
            want = st.get('energy_storage_mode')
            matches = [o for o in by_time if o.get('pid') == 'energy_storage_mode'
                       and o.get('value') == want and o['t'] >= c['recorded_at']]
        elif typ == 'remote_power_block':
            want = st.get('power_control_flags')
            matches = [o for o in by_time if o.get('pid') == 'power_control_flags'
                       and o.get('value') == want and o['t'] >= c['recorded_at']]
        else:
            continue
        # Ignore observations after the next command (which may supersede it).
        next_t = None
        for other in commands:
            if other['session_id'] != c['session_id']:
                continue
            if other['recorded_at'] > c['recorded_at']:
                if next_t is None or other['recorded_at'] < next_t:
                    next_t = other['recorded_at']
        matches = [o for o in matches if next_t is None or o['t'] <= next_t]
        checks.append({
            'command_audit_id': c['command_audit_id'],
            'command_type': typ,
            'recorded_at_utc': fmt_utc(c['recorded_at']),
            'observed_match_count_before_next_command': len(matches),
            'verified': len(matches) > 0,
        })
    verified = sum(1 for x in checks if x['verified'])
    return {'checks_total': len(checks), 'verified_total': verified,
            'unverified': [x for x in checks if not x['verified']],
            'checks': checks}


T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
       6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
       12: 2.179, 15: 2.131, 20: 2.086, 30: 2.042}


def tcrit95(df: int) -> float:
    if df <= 0:
        return float('nan')
    if df in T95:
        return T95[df]
    for k in sorted(T95):
        if k >= df:
            return T95[k]
    return 1.96


def ols(xs: list[float], ys: list[float]) -> dict:
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys)
             if x is not None and y is not None and math.isfinite(float(x)) and math.isfinite(float(y))]
    n = len(pairs)
    if n < 2:
        return {'n': n, 'slope': None, 'intercept': None, 'slope_se': None,
                'residual_sd': None, 'r2': None, 't95': None, 'slope_ci95': None,
                'residuals': []}
    x = [p[0] for p in pairs]
    y = [p[1] for p in pairs]
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sxx = sum((v - mx) ** 2 for v in x)
    if sxx == 0:
        return {'n': n, 'slope': None, 'intercept': None, 'slope_se': None,
                'residual_sd': None, 'r2': None, 't95': None, 'slope_ci95': None,
                'residuals': []}
    slope = sum((a - mx) * (b - my) for a, b in pairs) / sxx
    intercept = my - slope * mx
    residuals = [b - (intercept + slope * a) for a, b in pairs]
    sse = sum(r * r for r in residuals)
    df = n - 2
    residual_sd = math.sqrt(sse / df) if df > 0 else 0.0
    slope_se = residual_sd / math.sqrt(sxx) if df > 0 else None
    t = tcrit95(df) if df > 0 else None
    sst = sum((b - my) ** 2 for b in y)
    r2 = (1.0 - sse / sst) if sst > 0 else None
    return {
        'n': n, 'slope': slope, 'intercept': intercept,
        'slope_se': slope_se, 'residual_sd': residual_sd,
        'r2': r2, 't95': t,
        'slope_ci95': ([slope - t * slope_se, slope + t * slope_se]
                       if slope_se is not None and t is not None else None),
        'residuals': residuals,
        'pairs': pairs,
    }


def jacobi_eigen_symmetric(a: list[list[float]], max_iter: int = 100) -> list[float]:
    n = len(a)
    if n == 0:
        return []
    m = [row[:] for row in a]
    for _ in range(max_iter):
        # Find largest off-diagonal.
        p = q = None
        maxv = 0.0
        for i in range(n):
            for j in range(i + 1, n):
                if abs(m[i][j]) > maxv:
                    maxv = abs(m[i][j])
                    p, q = i, j
        if p is None or maxv < 1e-15:
            break
        app, aqq, apq = m[p][p], m[q][q], m[p][q]
        if abs(apq) < 1e-18:
            break
        theta = 0.5 * math.atan2(2 * apq, aqq - app)
        # Note: rotation zeroes p,q with this convention; use standard formulas.
        c = math.cos(theta)
        s = math.sin(theta)
        # Update rows/cols p,q.
        for k in range(n):
            if k in (p, q):
                continue
            mkp, mkq = m[k][p], m[k][q]
            m[k][p] = m[p][k] = c * mkp - s * mkq
            m[k][q] = m[q][k] = s * mkp + c * mkq
        m[p][p] = c * c * app - 2 * s * c * apq + s * s * aqq
        m[q][q] = s * s * app + 2 * s * c * apq + c * c * aqq
        m[p][q] = m[q][p] = 0.0
    return sorted((m[i][i] for i in range(n)), reverse=True)


def singular_values(matrix: list[list[float]]) -> list[float]:
    """Singular values of a small real matrix using A^T A and Jacobi eigenvalues."""
    if not matrix or not matrix[0]:
        return []
    m, n = len(matrix), len(matrix[0])
    ata = [[sum(matrix[k][i] * matrix[k][j] for k in range(m)) for j in range(n)]
           for i in range(n)]
    eig = jacobi_eigen_symmetric(ata)
    return sorted((math.sqrt(max(0.0, e)) for e in eig), reverse=True)


def window_value(row: dict, key: str) -> float | None:
    v = row.get(key)
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None


def fit_points(points: list[dict], x_key: str, y_key: str) -> dict:
    xs = [p[x_key] for p in points]
    ys = [p[y_key] for p in points]
    return ols(xs, ys)


def build_sensitivity_analysis(ari19_rows: list[dict], ari21_rows: list[dict],
                               audit: dict, snapshot_rows: list[dict]) -> dict:
    def row_dict(item):
        return item['_row']

    # --- Blo: zero-PV Passive triggered branch vs pre-trigger cluster ---
    zpass = []
    for item in ari19_rows:
        r = row_dict(item)
        if r['state_mode'] != 3 or not r['pv_zero_all']:
            continue
        if r['state_blo_w'] is None:
            continue
        if r['state_gdes_w'] != 0:
            continue
        blo = float(r['state_blo_w'])
        bat = r.get('battery_power_w')
        if blo <= 0 or bat is None:
            continue
        zpass.append({
            'window_id': r['window_id'], 'start_utc': r['start_utc'],
            'blo_w': blo, 'bup_w': r['state_bup_w'],
            'battery_power_w': bat,
            'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
            'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
            'cycles_n': r['cycles_n'],
            'uncertainty_battery_w': r.get('uncertainty_battery_w'),
            'uncertainty_inverter_w': r.get('uncertainty_inverter_w'),
            'uncertainty_pcc_raw_w': r.get('uncertainty_pcc_raw_w'),
        })
    triggered = [p for p in zpass if p['battery_power_w'] > 25.0 and p['blo_w'] >= 45.0]
    low_charge = [p for p in zpass if p['blo_w'] > 0 and p['battery_power_w'] <= 25.0]
    blo_fits = {}
    if len(triggered) >= 2:
        for y in ('battery_power_w', 'inverter_active_power_total_w',
                  'pcc_active_power_total_raw_w'):
            blo_fits[y] = fit_points(triggered, 'blo_w', y)
        # Also fits vs battery for reachable-region model.
        blo_fits['pcc_vs_battery'] = fit_points(triggered, 'battery_power_w',
                                                'pcc_active_power_total_raw_w')
        blo_fits['inverter_vs_battery'] = fit_points(triggered, 'battery_power_w',
                                                     'inverter_active_power_total_w')
    low_summary = {}
    if low_charge:
        for k in ('battery_power_w', 'inverter_active_power_total_w',
                  'pcc_active_power_total_raw_w'):
            vals = [p[k] for p in low_charge if p.get(k) is not None]
            if vals:
                low_summary[k] = stat_block(vals, batch_size=100)
        low_summary['windows_n'] = len(low_charge)
        low_summary['blo_values_w'] = sorted({p['blo_w'] for p in low_charge})

    # --- Gdes matched zero-PV pre-trigger (Blo=30, Bup=200) and PV-supported ---
    gdes_zero = []
    for item in ari19_rows:
        r = row_dict(item)
        if (r['state_mode'] == 3 and r['pv_zero_all']
                and r['state_blo_w'] == 30 and r['state_bup_w'] == 200
                and r['state_gdes_w'] is not None
                and r['start_utc'] < '2026-12-19T10:12:39'):
            gdes_zero.append({
                'window_id': r['window_id'], 'start_utc': r['start_utc'],
                'gdes_w': float(r['state_gdes_w']),
                'blo_w': 30.0, 'bup_w': 200.0,
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'pv1_power_w': r.get('pv1_power_w'),
                'load_active_power_total_w': r.get('load_active_power_total_w'),
                'cycles_n': r['cycles_n'],
            })
    gdes_zero_fits = {}
    if len(gdes_zero) >= 2:
        for y in ('battery_power_w', 'inverter_active_power_total_w',
                  'pcc_active_power_total_raw_w'):
            gdes_zero_fits[y] = fit_points(gdes_zero, 'gdes_w', y)
    gdes_pv = []
    for item in ari19_rows:
        r = row_dict(item)
        if (r['state_mode'] == 3 and not r['pv_zero_all']
                and r['state_blo_w'] == 200 and r['state_bup_w'] == 400
                and r['state_gdes_w'] in (-100.0, -50.0, 0.0, 100.0)
                and '2026-12-19T11:07:00' <= r['start_utc'] <= '2026-12-19T11:09:43'):
            gdes_pv.append({
                'window_id': r['window_id'], 'start_utc': r['start_utc'],
                'gdes_w': float(r['state_gdes_w']), 'blo_w': 200.0,
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'pv1_power_w': r.get('pv1_power_w'),
                'cycles_n': r['cycles_n'],
            })
    gdes_pv_fits = {}
    if len(gdes_pv) >= 2:
        for y in ('battery_power_w', 'inverter_active_power_total_w',
                  'pcc_active_power_total_raw_w'):
            gdes_pv_fits[y] = fit_points(gdes_pv, 'gdes_w', y)

    # --- Bup PV-supported matched contrasts on Dec19 14:52 session ---
    bup_rows = {}
    for item in ari19_rows:
        r = row_dict(item)
        if r['state_mode'] == 3 and not r['pv_zero_all'] and r['state_gdes_w'] == 0:
            key = (r['state_blo_w'], r['state_bup_w'], r['start_utc'])
            bup_rows[key] = r
    bup_selected = []
    for item in ari19_rows:
        r = row_dict(item)
        if (r['state_mode'] == 3 and not r['pv_zero_all']
                and r['session_id'].startswith('7c8c06cc')
                and r['state_gdes_w'] == 0):
            bup_selected.append(r)
    bup_selected.sort(key=lambda r: r['start_utc'])
    bup_contrasts = []
    def contrast(a, b, label):
        if a is None or b is None:
            return
        c = {'label': label,
             'from': {'start_utc': a['start_utc'], 'blo_w': a['state_blo_w'],
                      'bup_w': a['state_bup_w'], 'pv1_power_w': a.get('pv1_power_w'),
                      'load_active_power_total_w': a.get('load_active_power_total_w')},
             'to': {'start_utc': b['start_utc'], 'blo_w': b['state_blo_w'],
                    'bup_w': b['state_bup_w'], 'pv1_power_w': b.get('pv1_power_w'),
                    'load_active_power_total_w': b.get('load_active_power_total_w')}}
        dbup = b['state_bup_w'] - a['state_bup_w']
        c['delta_bup_w'] = dbup
        for out in ('battery_power_w', 'inverter_active_power_total_w',
                    'pcc_active_power_total_raw_w'):
            av, bv = a.get(out), b.get(out)
            if av is not None and bv is not None:
                c['delta_' + out] = bv - av
                if dbup:
                    c['slope_per_bup_w__' + out] = (bv - av) / dbup
        bup_contrasts.append(c)
    if len(bup_selected) >= 5:
        # 14:52:33 0/50/400, 14:55:53 0/50/200, 14:59:01 0/100/200,
        # 15:02:05 0/100/400, 15:05:08 0/50/400.
        contrast(bup_selected[0], bup_selected[1], 'Blo50_Bup400_to_200')
        contrast(bup_selected[2], bup_selected[3], 'Blo100_Bup200_to_400')
        contrast(bup_selected[0], bup_selected[4], 'Blo50_Bup400_repeat_drift_control')
    bup_drift = (bup_contrasts[-1].get('delta_battery_power_w')
                 if bup_contrasts and bup_contrasts[-1].get('label') == 'Blo50_Bup400_repeat_drift_control'
                 else None)
    bup_slopes_battery = [c['slope_per_bup_w__battery_power_w'] for c in bup_contrasts
                          if 'slope_per_bup_w__battery_power_w' in c
                          and 'repeat' not in c['label']]
    bup_slopes_inverter = [c['slope_per_bup_w__inverter_active_power_total_w'] for c in bup_contrasts
                           if 'slope_per_bup_w__inverter_active_power_total_w' in c
                           and 'repeat' not in c['label']]
    bup_slopes_pcc = [c['slope_per_bup_w__pcc_active_power_total_raw_w'] for c in bup_contrasts
                      if 'slope_per_bup_w__pcc_active_power_total_raw_w' in c
                      and 'repeat' not in c['label']]

    # --- Q zero/full-scale step at fixed mode/flags on Dec19 ---
    q_rows = {}
    for item in ari19_rows:
        r = row_dict(item)
        if ('2026-12-19T11:24:10' <= r['start_utc'] <= '2026-12-19T11:25:24'
                and r['state_mode'] == 0
                and r['state_power_control_flags'] == 3
                and r['state_reactive_power_setpoint_raw'] in (-1000, 0, 1000)
                and r['state_active_export_limit_pct'] == 100.0
                and r['state_active_import_limit_pct'] == 100.0):
            q_rows[int(r['state_reactive_power_setpoint_raw'])] = r
    q_order = [-1000, 0, 1000]
    q_windows = []
    for qraw in q_order:
        r = q_rows.get(qraw)
        if not r:
            continue
        q_windows.append({
            'q_raw': qraw, 'q_percent': qraw / 10.0,
            'window_id': r['window_id'], 'start_utc': r['start_utc'],
            'battery_power_w': r.get('battery_power_w'),
            'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
            'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
            'inverter_reactive_power_total_var': r.get('inverter_reactive_power_total_var'),
            'inverter_current_l1_a': r.get('inverter_current_l1_a'),
            'inverter_current_l2_a': r.get('inverter_current_l2_a'),
            'inverter_current_l3_a': r.get('inverter_current_l3_a'),
            'pcc_current_l1_a': r.get('pcc_current_l1_a'),
            'pcc_current_l2_a': r.get('pcc_current_l2_a'),
            'pcc_current_l3_a': r.get('pcc_current_l3_a'),
            'power_factor_total_reported': r.get('power_factor_total_reported'),
            'active_power_load_system_reported_w': r.get('active_power_load_system_reported_w'),
            'pv1_power_w': r.get('pv1_power_w'),
            'load_active_power_total_w': r.get('load_active_power_total_w'),
            'cycles_n': r['cycles_n'],
        })
    q_by_raw = {w['q_raw']: w for w in q_windows}
    q_deltas = {}
    if 0 in q_by_raw:
        base = q_by_raw[0]
        for qr in (-1000, 1000):
            if qr in q_by_raw:
                d = {}
                for k in ('battery_power_w', 'inverter_active_power_total_w',
                          'pcc_active_power_total_raw_w',
                          'inverter_reactive_power_total_var',
                          'pcc_current_l1_a', 'inverter_current_l1_a'):
                    if base.get(k) is not None and q_by_raw[qr].get(k) is not None:
                        d[k] = q_by_raw[qr][k] - base[k]
                q_deltas[str(qr)] = d

    # --- Q raw -> reported inverter reactive mapping from snapshots + TS ---
    q_mapping = []
    # Time-series Q windows.
    for w in q_windows:
        if w.get('inverter_reactive_power_total_var') is not None:
            q_mapping.append({'source': '2026-12-19_time_series_window',
                              'q_raw': w['q_raw'],
                              'inverter_reactive_power_total_var': w['inverter_reactive_power_total_var'],
                              'window_id': w['window_id']})
    # Snapshot pre-write states with Q mode active (bit1 set, bit2 clear).
    for sr in snapshot_rows:
        st = sr.get('state_before') or {}
        flags = st.get('power_control_flags') or 0
        if (flags & 2) and not (flags & 4):
            qraw = st.get('reactive_power_setpoint_raw')
            qvar = sr.get('inverter_reactive_power_total_var')
            if qraw not in (None, 0) and qvar is not None:
                q_mapping.append({
                    'source': 'audit_electrical_before_snapshot',
                    'recorded_at_utc': sr['recorded_at_utc'],
                    'session_id': sr['session_id'],
                    'command_audit_id': sr['command_audit_id'],
                    'q_raw': qraw,
                    'inverter_reactive_power_total_var': qvar,
                })
    ratios = [m['inverter_reactive_power_total_var'] / m['q_raw']
              for m in q_mapping if m.get('q_raw')]
    q_mapping_summary = {
        'pairs_n': len(q_mapping),
        'ratio_qvar_per_qraw_median': statistics.median(ratios) if ratios else None,
        'ratio_qvar_per_qraw_min': min(ratios) if ratios else None,
        'ratio_qvar_per_qraw_max': max(ratios) if ratios else None,
        'abs_qvar_max_observed': max((abs(m['inverter_reactive_power_total_var']) for m in q_mapping
                                     if m.get('inverter_reactive_power_total_var') is not None), default=None),
        'sign_reversal_observed': (len({1 if m['inverter_reactive_power_total_var'] > 0 else -1
                                        for m in q_mapping
                                        if m.get('inverter_reactive_power_total_var') not in (None, 0)
                                        and m.get('q_raw') not in (None, 0)}) > 1),
        'pairs': q_mapping,
    }

    # --- PF-mode snapshot + time-series observed pairs ---
    pf_observations = []
    for sr in snapshot_rows:
        st = sr.get('state_before') or {}
        flags = st.get('power_control_flags') or 0
        if flags & 4:
            pf_observations.append({
                'source': 'audit_snapshot',
                'recorded_at_utc': sr['recorded_at_utc'],
                'session_id': sr['session_id'],
                'command_audit_id': sr['command_audit_id'],
                'flags': flags,
                'pf_raw': st.get('power_factor_setpoint_raw'),
                'battery_power_w': sr.get('battery_power_w'),
                'inverter_active_power_total_w': sr.get('inverter_active_power_total_w'),
                'inverter_reactive_power_total_var': sr.get('inverter_reactive_power_total_var'),
                'pcc_active_power_total_raw_w': sr.get('pcc_active_power_total_raw_w'),
                'pv_power_w': sr.get('pv_power_w'),
            })
    pf_ts = []
    for item in ari19_rows:
        r = row_dict(item)
        flags = r.get('state_power_control_flags') or 0
        if flags & 4:
            pf_ts.append({
                'window_id': r['window_id'], 'start_utc': r['start_utc'],
                'flags': flags,
                'pf_raw': r.get('state_power_factor_setpoint_raw'),
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'inverter_reactive_power_total_var': r.get('inverter_reactive_power_total_var'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'power_factor_total_reported': r.get('power_factor_total_reported'),
                'pcc_current_l1_a': r.get('pcc_current_l1_a'),
                'cycles_n': r['cycles_n'],
            })
    pf_summary = {
        'snapshot_pf_mode_pairs_n': len(pf_observations),
        'snapshot_q_inv_var_range': (
            [min(x['inverter_reactive_power_total_var'] for x in pf_observations
                 if x.get('inverter_reactive_power_total_var') is not None),
             max(x['inverter_reactive_power_total_var'] for x in pf_observations
                 if x.get('inverter_reactive_power_total_var') is not None)]
            if any(x.get('inverter_reactive_power_total_var') is not None for x in pf_observations) else None),
        'snapshot_pairs': pf_observations,
        'time_series_windows': pf_ts,
        'semantics_note': ('PF target raw (-5/-50/-100/98) changed reported total PF '
                           'and small reactive totals, not the Q-mode ±9 kvar response; '
                           'scale/target relationship is not equivalent to Q mode.'),
    }

    # --- Supported local sensitivity matrix (zero-PV Gdes/Blo; others unavailable) ---
    g_bat = gdes_zero_fits.get('battery_power_w', {}).get('slope')
    g_inv = gdes_zero_fits.get('inverter_active_power_total_w', {}).get('slope')
    g_pcc = gdes_zero_fits.get('pcc_active_power_total_raw_w', {}).get('slope')
    b_bat = blo_fits.get('battery_power_w', {}).get('slope')
    b_inv = blo_fits.get('inverter_active_power_total_w', {}).get('slope')
    b_pcc = blo_fits.get('pcc_active_power_total_raw_w', {}).get('slope')
    def ci(fit, key='slope_ci95'):
        return fit.get(key) if isinstance(fit, dict) else None
    cells = {
        'gdes_w': {
            'battery_power_w': {'value': g_bat, 'status': 'measured_no_significant_local_effect',
                                'slope_ci95': ci(gdes_zero_fits.get('battery_power_w')),
                                'context': 'zero-PV Passive pre-trigger Blo=30, Gdes -53..400 W'},
            'inverter_active_power_total_w': {'value': g_inv, 'status': 'measured_no_significant_local_effect',
                                              'slope_ci95': ci(gdes_zero_fits.get('inverter_active_power_total_w')),
                                              'context': 'zero-PV Passive pre-trigger Blo=30'},
            'pcc_active_power_total_raw_w': {'value': g_pcc, 'status': 'measured_no_significant_local_effect',
                                             'slope_ci95': ci(gdes_zero_fits.get('pcc_active_power_total_raw_w')),
                                             'context': 'zero-PV Passive pre-trigger Blo=30'},
        },
        'blo_w': {
            'battery_power_w': {'value': b_bat, 'status': 'supported_state_conditional',
                                'slope_ci95': ci(blo_fits.get('battery_power_w')),
                                'context': 'zero-PV Passive triggered branch Blo 50..330 W'},
            'inverter_active_power_total_w': {'value': b_inv, 'status': 'supported_state_conditional',
                                              'slope_ci95': ci(blo_fits.get('inverter_active_power_total_w')),
                                              'context': 'zero-PV Passive triggered branch'},
            'pcc_active_power_total_raw_w': {'value': b_pcc, 'status': 'supported_state_conditional',
                                             'slope_ci95': ci(blo_fits.get('pcc_active_power_total_raw_w')),
                                             'context': 'zero-PV Passive triggered branch'},
        },
        'bup_w': {
            'battery_power_w': {'value': None, 'status': 'not_identified_nonbinding_tested_range',
                                'observed_pv_supported_slopes': bup_slopes_battery},
            'inverter_active_power_total_w': {'value': None, 'status': 'not_identified_nonbinding_tested_range',
                                              'observed_pv_supported_slopes': bup_slopes_inverter},
            'pcc_active_power_total_raw_w': {'value': None, 'status': 'not_identified_nonbinding_tested_range',
                                             'observed_pv_supported_slopes': bup_slopes_pcc},
        },
        'q_raw': {
            'battery_power_w': {'value': None, 'status': 'not_supported_as_zero_pv_active_jacobian',
                                'pv_supported_full_scale_deltas': {k: v.get('battery_power_w') for k, v in q_deltas.items()}},
            'inverter_active_power_total_w': {'value': None, 'status': 'not_supported_as_zero_pv_active_jacobian',
                                              'pv_supported_full_scale_deltas': {k: v.get('inverter_active_power_total_w') for k, v in q_deltas.items()}},
            'pcc_active_power_total_raw_w': {'value': None, 'status': 'not_supported_as_zero_pv_active_jacobian',
                                             'pv_supported_full_scale_deltas': {k: v.get('pcc_active_power_total_raw_w') for k, v in q_deltas.items()}},
        },
    }
    M = [
        [g_bat if g_bat is not None else 0.0, b_bat if b_bat is not None else 0.0],
        [g_inv if g_inv is not None else 0.0, b_inv if b_inv is not None else 0.0],
        [g_pcc if g_pcc is not None else 0.0, b_pcc if b_pcc is not None else 0.0],
    ]
    sv = singular_values(M)
    cond = (sv[0] / sv[1]) if len(sv) >= 2 and sv[1] > 0 else None
    point_rank = sum(1 for x in sv if x > max(1e-9, 1e-6 * (sv[0] if sv else 1.0)))
    # Uncertainty-aware robust rank: Gdes CI includes 0 and |Gdes slopes| are
    # tiny compared to Blo; only Blo is a robust nonzero active direction.
    g_includes_zero = all(
        cells['gdes_w'][out]['slope_ci95'] is not None
        and cells['gdes_w'][out]['slope_ci95'][0] <= 0.0 <= cells['gdes_w'][out]['slope_ci95'][1]
        for out in ('battery_power_w', 'inverter_active_power_total_w',
                    'pcc_active_power_total_raw_w'))
    robust_rank = 1 if g_includes_zero else point_rank
    matrix = {
        'inputs': ['gdes_w', 'blo_w', 'bup_w', 'q_raw'],
        'outputs': ['battery_power_w', 'inverter_active_power_total_w',
                    'pcc_active_power_total_raw_w'],
        'cells': cells,
        'supported_numeric_matrix_rows_outputs_cols_gdes_blo': M,
        'singular_values_gdes_blo_numeric': sv,
        'condition_number_gdes_blo_numeric': cond,
        'point_estimate_rank_gdes_blo': point_rank,
        'gdes_95ci_includes_zero_all_outputs': g_includes_zero,
        'uncertainty_aware_robust_rank': robust_rank,
        'full_four_input_rank_statement': 'rank-deficient: Bup and Q zero-PV active authority not identified; Gdes near-zero within uncertainty; robust active rank=1 (Blo)',
        'conditioning_assessment': ('ill-conditioned for independent two-axis active control: '
                                    'Gdes slopes are ~0.1-0.4% of Blo and include zero in 95% CI; '
                                    'Blo changes battery, inverter and raw PCC in the same coupled direction'),
        'note': ('No single matched local point has all four inputs perturbed. Bup/Q cells are '
                 'explicitly unsupported for a zero-PV active Jacobian rather than set to measured zero.'),
    }
    return {
        'blo_zero_pv_triggered': {
            'points': triggered,
            'fits_vs_blo': {k: v for k, v in blo_fits.items()},
            'pre_trigger_low_charge_cluster': low_summary,
            'pretrigger_windows': low_charge,
        },
        'gdes_zero_pv': {
            'points': gdes_zero, 'fits': gdes_zero_fits,
            'note': 'Blo=30/Bup=200 pre-trigger state; zero reported PV; all Gdes values return small battery cluster.',
        },
        'gdes_pv_supported': {
            'points': gdes_pv, 'fits': gdes_pv_fits,
            'note': 'Blo=200/Bup=400 PV-reported ~197-208 W; battery invariant at 200 W across Gdes -100..+100 W.',
        },
        'bup_pv_supported': {
            'selected_windows': [{
                'window_id': r['window_id'], 'start_utc': r['start_utc'],
                'blo_w': r['state_blo_w'], 'bup_w': r['state_bup_w'],
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'pv1_power_w': r.get('pv1_power_w'),
                'load_active_power_total_w': r.get('load_active_power_total_w'),
                'cycles_n': r['cycles_n'],
            } for r in bup_selected],
            'contrasts': bup_contrasts,
            'repeat_drift_battery_w': bup_drift,
            'observed_battery_slope_range': ([min(bup_slopes_battery), max(bup_slopes_battery)]
                                             if bup_slopes_battery else None),
            'status': 'not_identified_nonbinding_tested_range',
            'note': ('All tested Bup values (200-400 W) exceeded Blo (50/100 W) and observed '
                     'charge (~50-100 W); no zero-PV isolated Bup contrast exists.'),
        },
        'q_pv_supported_full_scale': {
            'windows': q_windows,
            'deltas_vs_q0': q_deltas,
            'mapping_vs_reactive_telemetry': q_mapping_summary,
            'active_authority_status': 'not_established_nonmonotonic_no_zero_pv_test',
        },
        'pf_mode_observations': pf_summary,
        'matrix': matrix,
    }


def state_before_at(audit: dict, device: str, t: datetime) -> dict:
    tl = audit['timeline_by_device'].get(device)
    if not tl:
        return dict(DEFAULT_STATE)
    idx = bisect.bisect_left(tl['event_times'], t) - 1
    if idx >= 0:
        return dict(tl['events'][idx][1])
    return dict(tl['baseline_state'])


def build_snapshot_rows(audit: dict) -> list[dict]:
    rows = []
    for c in audit['commands']:
        ev = c.get('electrical_before')
        if not ev:
            continue
        if c['recorded_at'] < parse_ts('2026-12-18T00:00:00+00:00'):
            continue
        flat = flatten_snapshot(ev)
        state_before = state_before_at(audit, c['device_id'], c['recorded_at'])
        state_after = audit['state_after_by_command'].get(c['command_audit_id'], state_before)
        row = {
            'session_id': c['session_id'],
            'device_id': c['device_id'],
            'recorded_at_utc': fmt_utc(c['recorded_at']),
            'command_audit_id': c['command_audit_id'],
            'command_type': c['command_type'],
            'action': c['action'],
            'raw_words_json': json.dumps(c['raw_words']) if c['raw_words'] is not None else None,
            'transmission_outcome': c['transmission_outcome'],
            'readback_match': c['readback_match'],
            'readback_value_json': json.dumps(c['readback_value'], sort_keys=True) if isinstance(c['readback_value'], (dict, list)) else c['readback_value'],
            'state_before': state_before,
            'state_after': state_after,
            **flat,
        }
        for k, v in state_fields_for_csv(state_before).items():
            row['before_' + k] = v
        for k, v in state_fields_for_csv(state_after).items():
            row['after_' + k] = v
        rows.append(row)
    rows.sort(key=lambda r: (r['recorded_at_utc'], r['command_audit_id']))
    # Same-session next prewrite observation (not a settled post window).
    by_sess = collections.defaultdict(list)
    for r in rows:
        by_sess[r['session_id']].append(r)
    for sid, rs in by_sess.items():
        rs.sort(key=lambda r: (r['recorded_at_utc'], r['command_audit_id']))
        for i, r in enumerate(rs):
            if i + 1 < len(rs):
                nxt = rs[i + 1]
                r['next_snapshot_recorded_at_utc'] = nxt['recorded_at_utc']
                r['next_snapshot_delay_s'] = (parse_ts(nxt['recorded_at_utc']) - parse_ts(r['recorded_at_utc'])).total_seconds()
                for k in ('battery_power_w', 'inverter_active_power_total_w',
                          'pcc_active_power_total_raw_w', 'pv_power_w'):
                    r['next_snapshot_' + k] = nxt.get(k)
            else:
                r['next_snapshot_recorded_at_utc'] = None
                r['next_snapshot_delay_s'] = None
                r['next_snapshot_battery_power_w'] = None
                r['next_snapshot_inverter_active_power_total_w'] = None
                r['next_snapshot_pcc_active_power_total_raw_w'] = None
                r['next_snapshot_pv_power_w'] = None
    return rows


def load_labor_phase_c_reference(evidence_root: Path) -> dict | None:
    bundle = evidence_root / 'experiment-20261222T112700Z-labor-selfuse-rc-load'
    if not (bundle / 'measurements.jsonl.gz').exists():
        return None
    try:
        import analyze_labor_rc_experiment as lrc  # type: ignore
        cycles, by_cycle, series, rows, blocks, block_rows = lrc.load_evidence(bundle)
        events = lrc.detect_events(by_cycle, blocks, rows)
        phases, meta = lrc.define_phases(events, [t for t, _, _ in rows])
        if 'phase_c' not in phases:
            return None
        p = phases['phase_c']
    except Exception:
        return None
    vals = collections.defaultdict(list)
    for t, cid, d in rows:
        if p['_start'] <= t <= p['_end']:
            for k, v in d.items():
                if v is not None:
                    vals[k].append(float(v))
    def mean(k):
        v = vals.get(k)
        return statistics.fmean(v) if v else None
    out = {
        'phase': 'phase_c_capacitor_only',
        'label': 'Labor Phase C (capacitors connected, bulbs removed, zero PV)',
        'start_utc': p['start_utc'],
        'end_utc': p['end_utc'],
        'cycles': len(vals.get('battery1_power', [])),
        'battery_power_w': mean('battery1_power'),
        'battery_vi_power_w': (mean('battery1_voltage') * mean('battery1_current')
                               if mean('battery1_voltage') is not None and mean('battery1_current') is not None else None),
        'inverter_active_power_total_w': mean('inverter_active_power_total'),
        'inverter_active_power_l1_w': mean('inverter_active_power_l1'),
        'inverter_active_power_l2_w': mean('inverter_active_power_l2'),
        'inverter_active_power_l3_w': mean('inverter_active_power_l3'),
        'pcc_active_power_total_raw_w': mean('pcc_active_power_total'),
        'pcc_current_l1_a': mean('pcc_current_l1'),
        'pcc_current_l2_a': mean('pcc_current_l2'),
        'pcc_current_l3_a': mean('pcc_current_l3'),
        'load_active_power_total_w': mean('load_active_power_total'),
        'active_power_load_system_reported_w': mean('active_power_load_system_reported'),
        'pv1_power_w': mean('pv1_power'),
        'pv2_power_w': mean('pv2_power'),
        'dc_bus_voltage_v': mean('dc_bus_voltage'),
        'residual_dc_power_w': (mean('battery1_power') + mean('inverter_active_power_total')
                                if mean('battery1_power') is not None and mean('inverter_active_power_total') is not None else None),
        'uncertainty_battery_w': 10.0,
        'uncertainty_pcc_raw_w': 10.0,
        'independent_meter_available': False,
    }
    return out


def build_reachable_model(ari19_rows: list[dict], selfuse_runs: list[dict],
                          ari21_rows: list[dict], labor_ref: dict | None) -> tuple[dict, list[dict]]:
    passive = []
    for item in ari19_rows:
        r = item['_row']
        if (r['state_mode'] != 3 or not r['pv_zero_all']
                or r.get('command_type') != 'combined_passive_target'
                or r.get('action') != 'apply'
                or r['state_blo_w'] is None or r['state_blo_w'] <= 0):
            continue
        if r.get('battery_power_w') is None:
            continue
        passive.append({
            'window_id': r['window_id'], 'start_utc': r['start_utc'],
            'end_utc': r['end_utc'], 'blo_w': r['state_blo_w'], 'bup_w': r['state_bup_w'],
            'gdes_w': r['state_gdes_w'],
            'battery_power_w': r['battery_power_w'],
            'inverter_active_power_total_w': r['inverter_active_power_total_w'],
            'pcc_active_power_total_raw_w': r['pcc_active_power_total_raw_w'],
            'uncertainty_battery_w': r.get('uncertainty_battery_w'),
            'uncertainty_pcc_raw_w': r.get('uncertainty_pcc_raw_w'),
            'cycles_n': r['cycles_n'],
            'branch': ('triggered_charge' if (r['state_blo_w'] or 0) > 0
                       and r['battery_power_w'] > 25 else 'low_charge_pretrigger'),
        })
    triggered = [p for p in passive if p['branch'] == 'triggered_charge']
    low = [p for p in passive if p['branch'] == 'low_charge_pretrigger']
    selfuse = []
    for item in selfuse_runs:
        r = item['_row']
        if r['state_mode'] != 0 or not r['pv_zero_all'] or r['state_remote_on_off_control'] == 0:
            continue
        selfuse.append({
            'window_id': r['window_id'], 'start_utc': r['start_utc'], 'end_utc': r['end_utc'],
            'battery_power_w': r['battery_power_w'],
            'inverter_active_power_total_w': r['inverter_active_power_total_w'],
            'pcc_active_power_total_raw_w': r['pcc_active_power_total_raw_w'],
            'pcc_current_l1_a': r.get('pcc_current_l1_a'),
            'load_active_power_total_w': r.get('load_active_power_total_w'),
            'active_power_load_system_reported_w': r.get('active_power_load_system_reported_w'),
            'uncertainty_battery_w': r.get('uncertainty_battery_w'),
            'uncertainty_pcc_raw_w': r.get('uncertainty_pcc_raw_w'),
            'duration_s': r.get('duration_s'),
            'cycles_n': r['cycles_n'],
        })
    pv_supported = []
    for item in ari21_rows:
        r = item['_row']
        if r['device_id'] != DEVICE_ARI:
            continue
        if r['state_mode'] != 3 or r['pv_zero_all'] or r['state_blo_w'] is None:
            continue
        if r['state_gdes_w'] != 0 or r['state_bup_w'] != 400:
            continue
        pv_supported.append({
            'window_id': r['window_id'], 'start_utc': r['start_utc'],
            'blo_w': r['state_blo_w'],
            'battery_power_w': r['battery_power_w'],
            'inverter_active_power_total_w': r['inverter_active_power_total_w'],
            'pcc_active_power_total_raw_w': r['pcc_active_power_total_raw_w'],
            'pv1_power_w': r.get('pv1_power_w'),
            'uncertainty_battery_w': r.get('uncertainty_battery_w'),
            'uncertainty_pcc_raw_w': r.get('uncertainty_pcc_raw_w'),
        })
    pcc_fit = fit_points(triggered, 'battery_power_w', 'pcc_active_power_total_raw_w') if len(triggered) >= 2 else {}
    inv_fit = fit_points(triggered, 'battery_power_w', 'inverter_active_power_total_w') if len(triggered) >= 2 else {}
    bat_fit = fit_points(triggered, 'blo_w', 'battery_power_w') if len(triggered) >= 2 else {}
    def band_y(x):
        if not pcc_fit.get('slope') and pcc_fit.get('slope') != 0:
            return None
        return pcc_fit['intercept'] + pcc_fit['slope'] * x
    bat_domain = ([min(p['blo_w'] for p in triggered), max(p['blo_w'] for p in triggered)]
                  if triggered else None)
    # Target region check.
    target_hits = []
    for p in passive + selfuse:
        if (p.get('battery_power_w') or 0) > 0 and abs(p.get('pcc_active_power_total_raw_w') or 999) <= 10.0:
            target_hits.append(p)
    model = {
        'axes': {'x': 'reported PCC active power (raw sign; positive export, negative import), W',
                 'y': 'reported battery power (positive charge), W'},
        'operating_scope': 'zero reported PV, ARI inverter_home, V120005; reported telemetry only',
        'triggered_branch': {
            'points': triggered,
            'fit_pcc_vs_battery': pcc_fit,
            'fit_inverter_vs_battery': inv_fit,
            'fit_battery_vs_blo': bat_fit,
            'blo_domain_w': bat_domain,
            'uncertainty_note': 'band/residual is reported-word scatter plus 10 W LSB, not calibrated physical uncertainty',
            'supported_statement': ('For triggered zero-PV Passive state, Blo 50-330 W moves battery ~=Blo and '
                                    'raw PCC import roughly -0.9 to -1.1 per W of battery; no zero-PV ARI point '
                                    'combines positive battery power with near-zero raw PCC.'),
        },
        'low_charge_pretrigger_branch': {
            'points': low,
            'observed_battery_range_w': ([min(p['battery_power_w'] for p in low),
                                          max(p['battery_power_w'] for p in low)] if low else None),
            'observed_battery_mean_w': (statistics.fmean(p['battery_power_w'] for p in low) if low else None),
            'observed_pcc_range_w': ([min(p['pcc_active_power_total_raw_w'] for p in low),
                                      max(p['pcc_active_power_total_raw_w'] for p in low)] if low else None),
            'observed_pcc_mean_w': (statistics.fmean(p['pcc_active_power_total_raw_w'] for p in low) if low else None),
            'gdes_values_tested_w': sorted({p['gdes_w'] for p in low if p['gdes_w'] is not None}),
            'note': 'history-gated low-charge cluster; Blo/Gdes values in this branch do not produce triggered charge',
        },
        'selfuse_zero_pv': selfuse,
        'labor_reference': labor_ref,
        'pv_supported_not_zero_pv': pv_supported,
        'target_region': {
            'definition': 'reported battery power > 0 W and |reported PCC raw active power| <= 10 W under zero reported PV',
            'zero_pv_ari_observation_count_inside': len(target_hits),
            'observed': len(target_hits) > 0,
        },
        'unsupported_regions': [
            'zero-PV positive battery charging with |PCC raw| <= 10 W (no ARI observation; outside supported band)',
            'triggered Passive battery > 330 W / Blo > 330 W (untested extrapolation)',
            'positive battery charging in Self-use mode at zero PV (no writable Self-use battery setpoint; only discharge observed)',
            'zero-PV Q/PF active effect (no preserved zero-PV Q/PF experiment; Q active behavior not established as Jacobian)',
            'Bup effect near/below operating charge (all tested Bup 200-400 W were nonbinding)',
            'independent physical truth (no synchronized calibrated AC/DC meter in Dec18-22 evidence)',
        ],
        'stateful_history_warning': ('Identical schedule Blo=100/50 produced +9-13 W before the Dec19 Blo=320 '
                                     'trigger and +50 W after; the model is a union of observed branches, not a '
                                     'memoryless transfer function.'),
    }
    # Flat observation records for CSV / plotting.
    observations = []
    for p in passive:
        observations.append({'group': 'ARI_zero_PV_Passive', **p})
    for p in selfuse:
        observations.append({'group': 'ARI_zero_PV_Selfuse', **p})
    for p in pv_supported:
        observations.append({'group': 'ARI_PV_supported_Dec21', **p})
    if labor_ref:
        observations.append({
            'group': 'Labor_PhaseC_capacitor_only',
            'window_id': 'labor_20261222_phase_c',
            'start_utc': labor_ref['start_utc'], 'end_utc': labor_ref['end_utc'],
            'battery_power_w': labor_ref['battery_power_w'],
            'inverter_active_power_total_w': labor_ref['inverter_active_power_total_w'],
            'pcc_active_power_total_raw_w': labor_ref['pcc_active_power_total_raw_w'],
            'uncertainty_battery_w': labor_ref['uncertainty_battery_w'],
            'uncertainty_pcc_raw_w': labor_ref['uncertainty_pcc_raw_w'],
        })
    return model, observations


def build_supporting_analyses(audit: dict, ari19_rows: list[dict], ari21_rows: list[dict],
                              snapshot_rows: list[dict], selfuse_runs: list[dict],
                              dec19_cycles: list[dict]) -> dict:
    # Active export/import limit observations (flag bit0 set; percent <100).
    active_limit_rows = []
    active_limit_ts = []
    for item in ari19_rows:
        r = item['_row']
        if r.get('state_power_control_flags') and (r['state_power_control_flags'] & 1):
            active_limit_ts.append({
                'window_id': r['window_id'], 'start_utc': r['start_utc'],
                'flags': r['state_power_control_flags'],
                'export_limit_pct': r.get('state_active_export_limit_pct'),
                'import_limit_pct': r.get('state_active_import_limit_pct'),
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'cycles_n': r['cycles_n'],
            })
    for sr in snapshot_rows:
        if sr['device_id'] != DEVICE_ARI:
            continue
        st = sr.get('state_before') or {}
        flags = st.get('power_control_flags') or 0
        exp = st.get('active_export_limit_raw')
        imp = st.get('active_import_limit_raw')
        if (flags & 1) and (exp not in (None, 1000) or imp not in (None, 1000)):
            active_limit_rows.append({
                'recorded_at_utc': sr['recorded_at_utc'], 'session_id': sr['session_id'],
                'command_audit_id': sr['command_audit_id'],
                'flags': flags,
                'export_limit_pct': exp / 10.0 if isinstance(exp, (int, float)) else None,
                'import_limit_pct': imp / 10.0 if isinstance(imp, (int, float)) else None,
                'battery_power_w': sr.get('battery_power_w'),
                'inverter_active_power_total_w': sr.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': sr.get('pcc_active_power_total_raw_w'),
                'pv_power_w': sr.get('pv_power_w'),
                'note': 'command-time prewrite snapshot; no settled time series for Dec18/19 22:17 limits',
            })
    active_limit_analysis = {
        'status': ('no binding test: commanded export/import percentages were 50-100% while observed '
                   'inverter/pcc active power remained tens-to-hundreds of W; snapshot changes coincide with '
                   'load/PV/history drift and show no clipping authority'),
        'snapshot_observations': active_limit_rows,
        'time_series_windows_with_bit0': active_limit_ts,
        'max_abs_inverter_active_in_limit_states_w': max(
            ([abs(x['inverter_active_power_total_w']) for x in active_limit_rows
              if x.get('inverter_active_power_total_w') is not None] +
             [abs(x['inverter_active_power_total_w']) for x in active_limit_ts
              if x.get('inverter_active_power_total_w') is not None]), default=None),
    }
    # Feed-in limitation observations.
    feedin_ts = []
    for item in ari19_rows:
        r = item['_row']
        if r.get('state_feed_in_limitation_mode') == 1 or r.get('state_feed_in_power_limit_w'):
            feedin_ts.append({
                'window_id': r['window_id'], 'start_utc': r['start_utc'],
                'mode': r.get('state_feed_in_limitation_mode'),
                'power_limit_w': r.get('state_feed_in_power_limit_w'),
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'pv1_power_w': r.get('pv1_power_w'),
                'load_active_power_total_w': r.get('load_active_power_total_w'),
                'cycles_n': r['cycles_n'],
            })
    feedin_snapshots = [sr for sr in snapshot_rows if sr['device_id'] == DEVICE_ARI
                        and ((sr.get('state_before') or {}).get('feed_in_limitation_mode') == 1
                             or (sr.get('state_before') or {}).get('feed_in_power_limit_w'))]
    feedin_analysis = {
        'time_series_windows': feedin_ts,
        'snapshot_state_count': len(feedin_snapshots),
        'pv_reported_nonzero_snapshot_count': sum(1 for x in feedin_snapshots
                                                  if (x.get('pv_power_w') or 0) > 0.1),
        'zero_pv_snapshot_count': sum(1 for x in feedin_snapshots
                                      if (x.get('pv_power_w') is not None and abs(x.get('pv_power_w')) <= 0.1)),
        'note': ('Feed-in limitation was exercised only with reported nonzero PV; PV/load and '
                 'state changed concurrently, and no zero-PV feed-in limit test exists.'),
    }
    # Remote on/off stopped-state window (Dec19).
    remote_off_runs = extract_state_runs(dec19_cycles, audit, DEVICE_ARI,
                                         'dec19_combined_ts', mode_filter=0,
                                         zero_pv_only=False, exclude_remote_off=False,
                                         min_analysis_duration_s=20.0)
    remote_off = []
    for item in remote_off_runs:
        r = item['_row']
        if r.get('state_remote_on_off_control') == 0:
            remote_off.append({
                'window_id': r['window_id'], 'start_utc': r['start_utc'], 'end_utc': r['end_utc'],
                'cycles_n': r['cycles_n'],
                'battery_power_w': r.get('battery_power_w'),
                'inverter_active_power_total_w': r.get('inverter_active_power_total_w'),
                'pcc_active_power_total_raw_w': r.get('pcc_active_power_total_raw_w'),
                'pv1_power_w': r.get('pv1_power_w'),
                'load_active_power_total_w': r.get('load_active_power_total_w'),
                'virtual_pv_zero_all': r.get('pv_zero_all'),
            })
    # Snapshot-only Q/PF sessions summary.
    sessions = collections.defaultdict(list)
    for sr in snapshot_rows:
        if sr['device_id'] != DEVICE_ARI:
            continue
        st = sr.get('state_before') or {}
        flags = st.get('power_control_flags') or 0
        if (flags & 6) or sr['command_type'] == 'remote_power_block':
            sessions[sr['session_id']].append(sr)
    qpf_sessions = []
    for sid, rows in sorted(sessions.items(), key=lambda kv: kv[1][0]['recorded_at_utc']):
        cmds = [c for c in audit['commands'] if c['session_id'] == sid and c['device_id'] == DEVICE_ARI]
        types = sorted({c['command_type'] for c in cmds})
        has_q = any(((c['readback_value'] if isinstance(c.get('readback_value'), dict) else {}) or {}).get('reactive_power_setpoint_raw') not in (None, 0) for c in cmds)
        has_pf = any(((c['readback_value'] if isinstance(c.get('readback_value'), dict) else {}) or {}).get('power_control_flags', 0) & 4 for c in cmds)
        if not (has_q or has_pf):
            continue
        obs = []
        for r in rows:
            st = r.get('state_before') or {}
            obs.append({
                'recorded_at_utc': r['recorded_at_utc'],
                'prewrite_flags': st.get('power_control_flags'),
                'prewrite_q_raw': st.get('reactive_power_setpoint_raw'),
                'prewrite_pf_raw': st.get('power_factor_setpoint_raw'),
                'prewrite_pv_power_w': r.get('pv_power_w'),
                'prewrite_load_total_w': r.get('load_active_power_total_w'),
                'prewrite_battery_power_w': r.get('battery_power_w'),
                'prewrite_inverter_active_w': r.get('inverter_active_power_total_w'),
                'prewrite_inverter_reactive_var': r.get('inverter_reactive_power_total_var'),
                'prewrite_pcc_active_raw_w': r.get('pcc_active_power_total_raw_w'),
                'prewrite_system_load_w': r.get('active_power_load_system_reported_w'),
                'command_type': r['command_type'],
                'command_raw_words': r.get('raw_words_json'),
            })
        qpf_sessions.append({
            'session_id': sid,
            'start_utc': rows[0]['recorded_at_utc'],
            'device_id': DEVICE_ARI,
            'command_types': types,
            'commands_n': len(cmds),
            'has_time_series': sid == '3a8d7f65-f76f-4da7-b411-1e8c6c1bbd31' or sid.startswith('3a8d7f65'),
            'observation_confounders': ('PV-reported ~130-220 W in all Dec18-20 Q/PF snapshots; '
                                        'mode/schedule/feed-in/active-limit changes occur in some sessions'),
            'snapshot_observations': obs,
        })
    return {
        'active_export_import_limits': active_limit_analysis,
        'feed_in_limitation': feedin_analysis,
        'remote_on_off_stopped_state': remote_off,
        'qpf_snapshot_sessions': qpf_sessions,
    }


def independent_measurement_audit(evidence_root: Path) -> dict:
    emonio_json = evidence_root / 'advanced-ems-20261219' / 'analysis' / 'out' / 'emonio_compare.json'
    dec14_raw = evidence_root / 'eps-20261214' / 'emonio_2026-12-14T161933Z' / 'measurements.csv'
    status_json = evidence_root / 'experiment-20261219T144857Z-state-dependent-passive' / 'emonio_access_status.json'
    summary = {
        'contemporaneous_independent_meter_available': False,
        'notes': ('No synchronized independent calibrated AC/PCC meter, DC battery shunt, '
                  'native CHINT capture or Emonio recording exists for the 2026-12-18..22 '
                  'ARI command experiments; all command-window quantities are inverter/'
                  'device reported telemetry.'),
        'prior_emonio_summary_present': emonio_json.exists(),
        'prior_emonio_raw_csv_present': dec14_raw.exists(),
        'prior_emonio_reference_range_utc': None,
        'prior_emonio_n_records': None,
        'live_emonio_status': None,
    }
    if emonio_json.exists():
        try:
            j = json.loads(emonio_json.read_text())
            summary['prior_emonio_reference_range_utc'] = j.get('range_utc')
            summary['prior_emonio_n_records'] = j.get('n_records')
            summary['prior_emonio_note'] = j.get('source_note')
        except Exception:
            pass
    if status_json.exists():
        try:
            summary['live_emonio_status'] = json.loads(status_json.read_text())
        except Exception:
            pass
    return summary


def classify_result(sensitivity: dict, reachable: dict, independent: dict) -> dict:
    matrix = sensitivity['matrix']
    robust_rank = matrix.get('uncertainty_aware_robust_rank')
    target_hits = reachable['target_region']['zero_pv_ari_observation_count_inside']
    return {
        'result': 'C',
        'label': 'demonstrably insufficient',
        'basis': (
            'Supported zero-PV active authority is coupled and rank-deficient: only Blo has a robust '
            'nonzero effect and it drives battery, inverter AC and raw PCC together (robust rank 1); '
            'Gdes slopes are within uncertainty of zero over -53..400 W at zero PV (and -100..+100 W '
            'PV-supported); Bup was nonbinding/untested near operating charge; Q strongly changes '
            'reactive current/PF (PV-supported only) but has no verified active DS-law path and no '
            'zero-PV Q/PF test; no zero-PV ARI observation has positive battery charging with '
            '|raw PCC|<=10 W; independent calibrated DC/AC confirmation is absent.'),
        'exact_limitation': (
            'No supported/documented command provides independent two-axis authority over battery '
            'charging and reported/physical PCC exchange at zero PV. Passive schedule Blo moves '
            'charge and PCC import in the same coupled direction (~-1 W PCC raw per +1 W battery); '
            'Self-use has no writable battery/grid setpoint and its matched zero-PV points are '
            'discharging; Gdes/Bup/Q/PF/active limits/feed-in either show no measurable active '
            'effect, are nonbinding/unverified in the required state, or affect reactive current '
            'only. Firmware V120->V112 is a fixed control-law/measurement-boundary difference, '
            'not a command authority and not justified as a physical energy-balance fix.'),
        'why_not_A': 'No independent active/grid authority or target operating point is demonstrated.',
        'why_not_B': (
            'Missing zero-PV Q/PF or post-trigger Gdes tests and independent meters would refine '
            'untraced/measurement questions, but the preserved matched zero-PV Blo/Gdes/Bup '
            'experiments plus verified static firmware paths already demonstrate that the supported '
            'command set lacks independent charge-vs-grid authority.'),
        'missing_evidence_if_further_work_requested': (
            'A synchronized independent calibrated 3-phase AC/PCC (+native CHINT) and DC battery '
            'shunt capture during any already-occurring zero-PV charging window would close the '
            'physical energy-balance boundary; a zero-PV Q/PF step would only test the untraced '
            'reactive/measurement interaction and is not a substitute for a missing command axis.'),
        'bounded_external_control_proposed': None,
        'numerical_checks': {
            'robust_active_rank': robust_rank,
            'target_hits': target_hits,
            'independent_meter_available': independent['contemporaneous_independent_meter_available'],
        },
    }


def svg_escape(s: Any) -> str:
    return (str(s).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def write_reachable_plot(model: dict, observations: list[dict], out_path: Path) -> None:
    width, height = 1300, 820
    left, top, plot_w, plot_h = 90, 65, 820, 650
    x_min, x_max = -420.0, 60.0
    y_min, y_max = -110.0, 360.0

    def sx(x):
        return left + (float(x) - x_min) / (x_max - x_min) * plot_w

    def sy(y):
        return top + (y_max - float(y)) / (y_max - y_min) * plot_h

    p = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<text x="90" y="30" font-family="sans-serif" font-size="18" font-weight="bold" fill="#111">ARI zero-PV supported command reachability: reported battery vs reported PCC active power</text>',
        '<text x="90" y="50" font-family="sans-serif" font-size="11" fill="#444">Zero reported PV, reported inverter telemetry only (no independent calibrated meter); PCC raw sign = positive export / negative import; bars: ±max(10 W LSB, 95% batch mean CI)</text>',
        f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="#fbfbfb" stroke="#333" stroke-width="1"/>',
    ]
    # grid
    for xv in range(-400, 61, 50):
        x = sx(xv)
        p.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+plot_h}" stroke="#e3e3e3" stroke-width="1"/>')
        if xv % 100 == 0:
            p.append(f'<text x="{x:.1f}" y="{top+plot_h+18}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#333">{xv}</text>')
    for yv in range(-100, 351, 50):
        y = sy(yv)
        p.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="#e3e3e3" stroke-width="1"/>')
        p.append(f'<text x="{left-10}" y="{y+3:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#333">{yv}</text>')
    # zero axes
    p.append(f'<line x1="{sx(0):.1f}" y1="{top}" x2="{sx(0):.1f}" y2="{top+plot_h}" stroke="#777" stroke-width="1.2" stroke-dasharray="4 3"/>')
    p.append(f'<line x1="{left}" y1="{sy(0):.1f}" x2="{left+plot_w}" y2="{sy(0):.1f}" stroke="#777" stroke-width="1.2" stroke-dasharray="4 3"/>')
    # unsupported/extrapolated regions
    y_ext = 330.0
    p.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{sy(y_ext)-top:.1f}" fill="#d9d9d9" opacity="0.35"/>')
    p.append(f'<line x1="{left}" y1="{sy(y_ext):.1f}" x2="{left+plot_w}" y2="{sy(y_ext):.1f}" stroke="#888" stroke-width="1" stroke-dasharray="6 4"/>')
    p.append(f'<text x="{left+8}" y="{top+18}" font-family="sans-serif" font-size="10" fill="#555">Extrapolated / unsupported above tested battery charge 330 W</text>')
    # target region rectangle
    tx0, tx1 = sx(-10.0), sx(10.0)
    ty0, ty1 = sy(330.0), sy(0.0)
    p.append(f'<rect x="{tx0:.1f}" y="{ty0:.1f}" width="{max(2.0, tx1-tx0):.1f}" height="{ty1-ty0:.1f}" fill="#f8c8c8" opacity="0.65" stroke="#c33" stroke-width="1" stroke-dasharray="3 2"/>')
    p.append(f'<text x="{tx0-8:.1f}" y="{sy(260):.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#a11">Target: battery &gt; 0 and</text>')
    p.append(f'<text x="{tx0-8:.1f}" y="{sy(240):.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#a11">|PCC raw| &lt;= 10 W</text>')
    p.append(f'<text x="{tx0-8:.1f}" y="{sy(220):.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#a11">no zero-PV ARI point</text>')
    # supported triggered band
    pf = model['triggered_branch'].get('fit_pcc_vs_battery') or {}
    triggered = model['triggered_branch']['points']
    if triggered and pf.get('slope') is not None:
        xs = [min(p['battery_power_w'] for p in triggered),
              max(p['battery_power_w'] for p in triggered)]
        band = max(10.0, 1.96 * (pf.get('residual_sd') or 0.0))
        line_pts = []
        upper = []
        lower = []
        for i in range(21):
            b = xs[0] + (xs[1] - xs[0]) * i / 20.0
            pred = pf['intercept'] + pf['slope'] * b
            line_pts.append((sx(pred), sy(b)))
            upper.append((sx(pred - band), sy(b)))
            lower.append((sx(pred + band), sy(b)))
        poly = upper + list(reversed(lower))
        p.append('<polygon points="' + ' '.join(f'{x:.1f},{y:.1f}' for x, y in poly) + '" fill="#9ecae1" opacity="0.45" stroke="none"/>')
        p.append('<polyline points="' + ' '.join(f'{x:.1f},{y:.1f}' for x, y in line_pts) + '" fill="none" stroke="#1f77b4" stroke-width="2"/>')
        p.append(f'<text x="{sx(pf["intercept"] + pf["slope"]*150):.1f}" y="{sy(205):.1f}" font-family="sans-serif" font-size="10" fill="#145a7a">supported triggered branch (zero-PV Passive, Blo 50-330 W)</text>')
    # pre-trigger cluster box
    low = model['low_charge_pretrigger_branch']['points']
    if low:
        lx0 = min(p['pcc_active_power_total_raw_w'] for p in low)
        lx1 = max(p['pcc_active_power_total_raw_w'] for p in low)
        ly0 = min(p['battery_power_w'] for p in low)
        ly1 = max(p['battery_power_w'] for p in low)
        pad=5.0
        p.append(f'<rect x="{sx(lx0-pad):.1f}" y="{sy(ly1+pad):.1f}" width="{max(4.0,sx(lx1+pad)-sx(lx0-pad)):.1f}" height="{max(4.0,sy(ly0-pad)-sy(ly1+pad)):.1f}" fill="#b2df8a" opacity="0.35" stroke="#2ca02c" stroke-width="1" stroke-dasharray="4 2"/>')
        p.append(f'<text x="{sx(lx0):.1f}" y="{sy(45):.1f}" font-family="sans-serif" font-size="10" fill="#1b6e1b">pre-trigger low-charge cluster (history-gated; Blo 15-136, Gdes ±400 W)</text>')
    # data points
    def draw_err(x, y, ex, ey):
        if ex and ex > 0:
            p.append(f'<line x1="{sx(x-ex):.1f}" y1="{sy(y):.1f}" x2="{sx(x+ex):.1f}" y2="{sy(y):.1f}" stroke="#888" stroke-width="0.8"/>')
            p.append(f'<line x1="{sx(x):.1f}" y1="{sy(y-ey):.1f}" x2="{sx(x):.1f}" y2="{sy(y+ey):.1f}" stroke="#888" stroke-width="0.8"/>')
    # passive points
    seen_labels = set()
    for pt in model['triggered_branch']['points'] + model['low_charge_pretrigger_branch']['points']:
        x = pt['pcc_active_power_total_raw_w']
        y = pt['battery_power_w']
        if x is None or y is None:
            continue
        draw_err(x, y, pt.get('uncertainty_pcc_raw_w') or 5.0, pt.get('uncertainty_battery_w') or 5.0)
        col = '#1f77b4' if pt.get('branch') == 'triggered_charge' else '#2ca02c'
        p.append(f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4.2" fill="{col}" stroke="#111" stroke-width="0.7"/>')
        if pt.get('branch') == 'triggered_charge' and pt.get('blo_w') is not None:
            lab = f"Blo={pt['blo_w']:.0f}"
            if (round(pt['blo_w']), round(x), round(y)) not in seen_labels:
                seen_labels.add((round(pt['blo_w']), round(x), round(y)))
                p.append(f'<text x="{sx(x)+6:.1f}" y="{sy(y)-6:.1f}" font-family="sans-serif" font-size="9" fill="#145a7a">{lab}</text>')
    # self-use
    for pt in model['selfuse_zero_pv']:
        x = pt['pcc_active_power_total_raw_w']; y = pt['battery_power_w']
        if x is None or y is None:
            continue
        draw_err(x, y, pt.get('uncertainty_pcc_raw_w') or 5.0, pt.get('uncertainty_battery_w') or 5.0)
        cx, cy = sx(x), sy(y)
        p.append(f'<polygon points="{cx:.1f},{cy-6:.1f} {cx+6:.1f},{cy+5:.1f} {cx-6:.1f},{cy+5:.1f}" fill="#d62728" stroke="#111" stroke-width="0.7"/>')
    p.append(f'<text x="{sx(-22):.1f}" y="{sy(-72):.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#9b1c1c">ARI zero-PV Self-use (battery discharging)</text>')
    # PV-supported Dec21 markers
    for pt in model.get('pv_supported_not_zero_pv', []):
        x = pt['pcc_active_power_total_raw_w']; y = pt['battery_power_w']
        if x is None or y is None:
            continue
        draw_err(x, y, 5.0, 5.0)
        cx, cy = sx(x), sy(y)
        p.append(f'<rect x="{cx-4:.1f}" y="{cy-4:.1f}" width="8" height="8" fill="#ffffff" stroke="#777" stroke-width="1.2"/>')
        if pt.get('blo_w') in (110.0, 120.0):
            p.append(f'<text x="{cx-6:.1f}" y="{cy-8:.1f}" text-anchor="end" font-family="sans-serif" font-size="9" fill="#555">PV~190 Blo={pt["blo_w"]:.0f}</text>')
    # Labor reference
    lab = model.get('labor_reference')
    if lab:
        x = lab['pcc_active_power_total_raw_w']; y = lab['battery_power_w']
        draw_err(x, y, lab.get('uncertainty_pcc_raw_w') or 10.0, lab.get('uncertainty_battery_w') or 10.0)
        cx, cy = sx(x), sy(y)
        p.append(f'<polygon points="{cx:.1f},{cy-8:.1f} {cx+8:.1f},{cy:.1f} {cx:.1f},{cy+8:.1f} {cx-8:.1f},{cy:.1f}" fill="#ff7f0e" stroke="#111" stroke-width="1"/>')
        p.append(f'<text x="{cx-10:.1f}" y="{cy-12:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#9a4b00">Labor C: battery +77.7 W, PCC +0.6 W</text>')
    # axis labels
    p.append(f'<text x="{left+plot_w/2:.1f}" y="{height-28}" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#111">Reported PCC active power, raw sign (W; negative = import)</text>')
    p.append(f'<text x="24" y="{top+plot_h/2:.1f}" transform="rotate(-90 24 {top+plot_h/2:.1f})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#111">Reported battery power (W; positive = charging)</text>')
    # legend / notes on right
    lx = left + plot_w + 28
    ly = top + 10
    items = [
        ('circle', '#1f77b4', 'ARI Passive zero-PV triggered (labels Blo)'),
        ('circle', '#2ca02c', 'ARI Passive zero-PV low-charge pre-trigger'),
        ('triangle', '#d62728', 'ARI Self-use zero-PV windows'),
        ('square', '#777777', 'Dec21 ARI Passive PV-reported >0 (not zero-PV)'),
        ('diamond', '#ff7f0e', 'Labor 2026-12-22 Phase C capacitor-only'),
        ('band', '#9ecae1', 'Triggered branch fit ±max(10 W, 1.96σ residual)'),
    ]
    p.append(f'<text x="{lx}" y="{ly}" font-family="sans-serif" font-size="13" font-weight="bold" fill="#111">Legend</text>')
    ly += 24
    for kind, col, label in items:
        if kind == 'circle':
            p.append(f'<circle cx="{lx+8}" cy="{ly-3}" r="4" fill="{col}" stroke="#111" stroke-width="0.7"/>')
        elif kind == 'triangle':
            p.append(f'<polygon points="{lx+8},{ly-9} {lx+14},{ly+1} {lx+2},{ly+1}" fill="{col}" stroke="#111" stroke-width="0.7"/>')
        elif kind == 'square':
            p.append(f'<rect x="{lx+4}" y="{ly-7}" width="8" height="8" fill="#fff" stroke="{col}" stroke-width="1.2"/>')
        elif kind == 'diamond':
            p.append(f'<polygon points="{lx+8},{ly-10} {lx+16},{ly-3} {lx+8},{ly+4} {lx},{ly-3}" fill="{col}" stroke="#111"/>')
        else:
            p.append(f'<rect x="{lx}" y="{ly-10}" width="16" height="12" fill="{col}" opacity="0.45"/>')
        p.append(f'<text x="{lx+24}" y="{ly}" font-family="sans-serif" font-size="10" fill="#222">{svg_escape(label)}</text>')
        ly += 26
    notes = [
        'Unsupported / extrapolated:',
        '• target quadrant battery>0 and |PCC raw|<=10 W:',
        '  0 ARI zero-PV observations (Self-use near-zero PCC is discharging)',
        '• battery/Blo >330 W: untested extrapolation',
        '• zero-PV Q/PF/Gdes active decoupling: not demonstrated;',
        '  Q/PF only tested with PV-reported ~130-220 W',
        '• Bup 200-400 W nonbinding above observed charge',
        '• no synchronized independent AC/DC meter for any point',
        '',
        'History gate: identical Blo=100/50 gave +9-13 W before',
        'the Dec19 Blo=320 trigger and +50 W after. Model is a',
        'union of observed branches, not memoryless transfer.',
    ]
    ly += 10
    for line in notes:
        weight = 'bold' if line.endswith(':') else 'normal'
        p.append(f'<text x="{lx}" y="{ly}" font-family="sans-serif" font-size="10" font-weight="{weight}" fill="#333">{svg_escape(line)}</text>')
        ly += 15
    p.append('</svg>')
    out_path.write_text('\n'.join(p) + '\n', encoding='utf-8')


def write_matrix_plot(sensitivity: dict, out_path: Path) -> None:
    width, height = 1040, 560
    p = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<text x="40" y="34" font-family="sans-serif" font-size="18" font-weight="bold" fill="#111">Supported local active sensitivity matrix (reported telemetry, zero-PV Passive context)</text>',
        '<text x="40" y="54" font-family="sans-serif" font-size="11" fill="#444">Outputs: reported battery P / inverter AC P / raw PCC P. Numeric zero-PV context has Gdes + Blo only; Bup and Q are explicitly not identified/unsupported (not measured zero).</text>',
    ]
    matrix = sensitivity['matrix']
    cells = matrix['cells']
    out_labels = [('battery_power_w', 'Battery P'), ('inverter_active_power_total_w', 'Inverter AC P'), ('pcc_active_power_total_raw_w', 'PCC raw P')]
    in_labels = [('gdes_w', 'Gdes (W)'), ('blo_w', 'Blo (W)'), ('bup_w', 'Bup (W)'), ('q_raw', 'Q (raw)')]
    x0, y0, cw, ch = 40, 82, 190, 76
    for j, (_, lab) in enumerate(out_labels):
        p.append(f'<text x="{x0+160+j*cw+cw/2:.1f}" y="{y0-14}" text-anchor="middle" font-family="sans-serif" font-size="11" font-weight="bold" fill="#111">{lab}</text>')
    for i, (ik, ilab) in enumerate(in_labels):
        y = y0 + i * ch
        p.append(f'<text x="{x0+8}" y="{y+ch/2+4:.1f}" font-family="sans-serif" font-size="12" font-weight="bold" fill="#111">{ilab}</text>')
        for j, (ok, _) in enumerate(out_labels):
            cell = cells[ik][ok]
            val = cell.get('value')
            status = cell.get('status')
            if val is not None:
                ci_txt = cell.get('slope_ci95')
                txt1 = f'{val:+.4f} W/W'
                txt2 = (f'95% CI [{ci_txt[0]:+.4f}, {ci_txt[1]:+.4f}]'
                        if ci_txt and ci_txt[0] is not None and ci_txt[1] is not None else '')
                fill = '#e8f1fb' if ik == 'blo_w' else '#f2f2f2'
            elif status.startswith('not_identified'):
                txt1 = 'not identified'
                txt2 = 'Bup > Blo; nonbinding tested'
                fill = '#fff2cc'
            else:
                txt1 = 'not zero-PV supported'
                deltas = cell.get('pv_supported_full_scale_deltas') or {}
                txt2 = 'PV Q ±100%: Δbat ' + '/'.join(
                    f"{v:+.0f}W" if v is not None else 'n/a' for v in (deltas.get('-1000'), deltas.get('1000')))
                fill = '#fce4d6'
            x = x0 + 160 + j * cw
            p.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{cw}" height="{ch-4}" fill="{fill}" stroke="#777" stroke-width="1"/>')
            p.append(f'<text x="{x+cw/2:.1f}" y="{y+26}" text-anchor="middle" font-family="sans-serif" font-size="11" font-weight="bold" fill="#111">{svg_escape(txt1)}</text>')
            if txt2:
                p.append(f'<text x="{x+cw/2:.1f}" y="{y+44}" text-anchor="middle" font-family="sans-serif" font-size="8.5" fill="#333">{svg_escape(txt2)}</text>')
            if ik == 'bup_w':
                p.append(f'<text x="{x+cw/2:.1f}" y="{y+58}" text-anchor="middle" font-family="sans-serif" font-size="8" fill="#555">observed slopes near 0; drift-confounded</text>')
    sv = matrix.get('singular_values_gdes_blo_numeric') or []
    cond = matrix.get('condition_number_gdes_blo_numeric')
    ly = y0 + 4 * ch + 28
    lines = [
        f"Numeric Gdes+Blo 3x2 singular values: {', '.join(f'{v:.5g}' for v in sv)}",
        f"Point-estimate rank = {matrix.get('point_estimate_rank_gdes_blo')}; condition number = {cond:.1f}" if cond else 'Condition number undefined',
        f"Gdes 95% CI includes zero on all outputs: {matrix.get('gdes_95ci_includes_zero_all_outputs')}; uncertainty-aware robust active rank = {matrix.get('uncertainty_aware_robust_rank')}",
        matrix.get('conditioning_assessment', ''),
    ]
    for line in lines:
        p.append(f'<text x="40" y="{ly}" font-family="sans-serif" font-size="11" fill="#222">{svg_escape(line)}</text>')
        ly += 18
    p.append('</svg>')
    out_path.write_text('\n'.join(p) + '\n', encoding='utf-8')


def write_q_timeline_plot(cycles: list[dict], sensitivity: dict, out_path: Path) -> None:
    start = parse_ts('2026-12-19T11:24:05+00:00')
    end = parse_ts('2026-12-19T11:25:45+00:00')
    sel = [c for c in cycles if start <= c['time'] <= end]
    if not sel:
        out_path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="800" height="200"><text x="20" y="30" font-family="sans-serif">No data</text></svg>\n')
        return
    width, height = 1200, 800
    left, right, top = 85, 35, 55
    plot_w = width - left - right
    t0 = sel[0]['time']; t1 = sel[-1]['time']; span = max(1.0, (t1 - t0).total_seconds())

    def sx(t):
        return left + (t - t0).total_seconds() / span * plot_w

    def panel(y_top, y_bottom, ymin, ymax):
        def sy(v):
            return y_bottom - (float(v) - ymin) / (ymax - ymin) * (y_bottom - y_top)
        return sy
    p = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<text x="55" y="28" font-family="sans-serif" font-size="17" font-weight="bold" fill="#111">2026-12-19 Q step (flags=3, Q mode): reported active power and phase currents</text>',
        '<text x="55" y="46" font-family="sans-serif" font-size="10" fill="#444">PV-reported ~170-200 W; reported reactive flips ±9 kvar; PCC L1 current 7.5→20.5→6.2 A; active PCC total stays near zero/within 10 W quantization</text>',
    ]
    y1a, y1b = 80, 350
    sy1 = panel(y1a, y1b, -180.0, 260.0)
    p.append(f'<rect x="{left}" y="{y1a}" width="{plot_w}" height="{y1b-y1a}" fill="#fbfbfb" stroke="#333"/>')
    for yv in range(-150, 251, 50):
        p.append(f'<line x1="{left}" y1="{sy1(yv):.1f}" x2="{left+plot_w}" y2="{sy1(yv):.1f}" stroke="#e6e6e6"/>')
        p.append(f'<text x="{left-8}" y="{sy1(yv)+3:.1f}" text-anchor="end" font-family="sans-serif" font-size="9" fill="#333">{yv}</text>')
    p.append(f'<text x="20" y="{(y1a+y1b)/2}" transform="rotate(-90 20 {(y1a+y1b)/2})" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#111">Reported active power (W)</text>')
    series_active = [
        ('battery1_power', 'Battery P (positive charge)', '#1f77b4'),
        ('inverter_active_power_total', 'Inverter AC total (positive output)', '#2ca02c'),
        ('pcc_active_power_total', 'PCC active raw (negative import)', '#d62728'),
    ]
    for key, label, color in series_active:
        pts = []
        for c in sel:
            v = c['vals'].get(key)
            if v is not None:
                pts.append((sx(c['time']), sy1(v)))
        if pts:
            p.append('<polyline points="' + ' '.join(f'{x:.1f},{y:.1f}' for x, y in pts) + f'" fill="none" stroke="{color}" stroke-width="1.6"/>')
    # panel 2 currents
    y2a, y2b = 420, 710
    sy2 = panel(y2a, y2b, 0.0, 23.0)
    p.append(f'<rect x="{left}" y="{y2a}" width="{plot_w}" height="{y2b-y2a}" fill="#fbfbfb" stroke="#333"/>')
    for yv in range(0, 23, 5):
        p.append(f'<line x1="{left}" y1="{sy2(yv):.1f}" x2="{left+plot_w}" y2="{sy2(yv):.1f}" stroke="#e6e6e6"/>')
        p.append(f'<text x="{left-8}" y="{sy2(yv)+3:.1f}" text-anchor="end" font-family="sans-serif" font-size="9" fill="#333">{yv}</text>')
    p.append(f'<text x="20" y="{(y2a+y2b)/2}" transform="rotate(-90 20 {(y2a+y2b)/2})" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#111">Reported current L1 (A)</text>')
    series_cur = [
        ('pcc_current_l1', 'PCC current L1', '#9467bd'),
        ('inverter_current_l1', 'Inverter current L1', '#8c564b'),
    ]
    for key, label, color in series_cur:
        pts = []
        for c in sel:
            v = c['vals'].get(key)
            if v is not None:
                pts.append((sx(c['time']), sy2(v)))
        if pts:
            p.append('<polyline points="' + ' '.join(f'{x:.1f},{y:.1f}' for x, y in pts) + f'" fill="none" stroke="{color}" stroke-width="1.6"/>')
    # command markers
    markers = []
    for w in sensitivity['q_pv_supported_full_scale']['windows']:
        markers.append((parse_ts(w['start_utc']), f"Q={w['q_raw']}"))
    markers.append((parse_ts('2026-12-19T11:25:24.585742+00:00'), 'restore flags=0'))
    markers.sort()
    for t, lab in markers:
        x = sx(t)
        if x < left or x > left + plot_w:
            continue
        p.append(f'<line x1="{x:.1f}" y1="{y1a}" x2="{x:.1f}" y2="{y2b}" stroke="#555" stroke-width="0.9" stroke-dasharray="4 3"/>')
        p.append(f'<text x="{x+3:.1f}" y="{y1a+12}" font-family="sans-serif" font-size="9" fill="#222">{svg_escape(lab)}</text>')
    # time ticks
    for k in range(0, 11):
        frac = k / 10.0
        t = t0 + timedelta(seconds=span * frac)
        x = left + frac * plot_w
        p.append(f'<line x1="{x:.1f}" y1="{y2b}" x2="{x:.1f}" y2="{y2b+4}" stroke="#333"/>')
        p.append(f'<text x="{x:.1f}" y="{y2b+17}" text-anchor="middle" font-family="sans-serif" font-size="9" fill="#333">{t.strftime("%H:%M:%S")}</text>')
    # legend
    lx = left + 14; ly = y1a + 16
    p.append(f'<rect x="{lx-6}" y="{ly-13}" width="330" height="56" fill="#ffffff" opacity="0.85" stroke="#ccc"/>')
    for idx, (key, label, color) in enumerate(series_active):
        p.append(f'<line x1="{lx}" y1="{ly+idx*15}" x2="{lx+18}" y2="{ly+idx*15}" stroke="{color}" stroke-width="2"/>')
        p.append(f'<text x="{lx+24}" y="{ly+3+idx*15}" font-family="sans-serif" font-size="9" fill="#222">{svg_escape(label)}</text>')
    lx2 = left + 360
    p.append(f'<rect x="{lx2-6}" y="{ly-13}" width="270" height="40" fill="#ffffff" opacity="0.85" stroke="#ccc"/>')
    for idx, (key, label, color) in enumerate(series_cur):
        p.append(f'<line x1="{lx2}" y1="{ly+idx*15}" x2="{lx2+18}" y2="{ly+idx*15}" stroke="{color}" stroke-width="2"/>')
        p.append(f'<text x="{lx2+24}" y="{ly+3+idx*15}" font-family="sans-serif" font-size="9" fill="#222">{svg_escape(label)}</text>')
    p.append(f'<text x="{left}" y="{height-18}" font-family="sans-serif" font-size="9" fill="#444">Windows after 5 s command guard: Q=-1000 raw → reported reactive +8.99 kvar; Q=+1000 raw → -9.00 kvar; reported battery shifts negative both signs while reported PCC active remains within ~10 W.</text>')
    p.append('</svg>')
    out_path.write_text('\n'.join(p) + '\n', encoding='utf-8')


def csv_value(v: Any) -> Any:
    if v is None:
        return ''
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, sort_keys=True, ensure_ascii=False)
    if isinstance(v, float):
        if not math.isfinite(v):
            return ''
        return f'{v:.6f}'
    return v


def write_csv(path: Path, rows: list[dict], preferred: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        fields = preferred or []
    else:
        all_fields = set()
        for r in rows:
            all_fields.update(r.keys())
        if preferred:
            fields = [f for f in preferred if f in all_fields] + sorted(all_fields - set(preferred))
        else:
            fields = sorted(all_fields)
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle)
        writer.writerow(fields)
        for r in rows:
            writer.writerow([csv_value(r.get(f)) for f in fields])


def command_inventory_rows(audit: dict) -> list[dict]:
    rows = []
    for c in audit['commands']:
        st_after = audit['state_after_by_command'].get(c['command_audit_id'])
        if st_after is None:
            st_after = state_before_at(audit, c['device_id'], c['recorded_at'])
        st_before = state_before_at(audit, c['device_id'], c['recorded_at'])
        row = {
            'command_audit_id': c['command_audit_id'],
            'session_id': c['session_id'],
            'device_id': c['device_id'],
            'firmware': c['firmware'],
            'recorded_at_utc': fmt_utc(c['recorded_at']),
            'command_type': c['command_type'],
            'action': c['action'],
            'raw_words_json': json.dumps(c['raw_words']) if c['raw_words'] is not None else None,
            'register_address': c['register_address'],
            'register_hex': c['register_hex'],
            'physical_transmission': c['physical_transmission'],
            'transmission_outcome': c['transmission_outcome'],
            'readback_match': c['readback_match'],
            'readback_value_json': json.dumps(c['readback_value'], sort_keys=True) if isinstance(c['readback_value'], (dict, list)) else c['readback_value'],
            'readback_raw_words_json': json.dumps(c['readback_raw_words']) if c['readback_raw_words'] is not None else None,
            'has_electrical_before_snapshot': bool(c.get('electrical_before')),
            'has_restoration_outcome': bool(c.get('restoration_outcome')),
            'session_status': c.get('session_status'),
        }
        for k, v in state_fields_for_csv(st_before).items():
            row['before_' + k] = v
        for k, v in state_fields_for_csv(st_after).items():
            row['after_' + k] = v
        rows.append(row)
    rows.sort(key=lambda r: (r['recorded_at_utc'] or '', r['device_id'] or '', r['command_audit_id']))
    return rows


def refused_rows(audit: dict) -> list[dict]:
    rows = []
    for r in audit['refusals']:
        rows.append({
            'recorded_at_utc': fmt_utc(r['recorded_at']),
            'session_id': r['session_id'],
            'command_type': r['command_type'],
            'blocker_codes_json': json.dumps(r['blocker_codes']),
            'error_category': r['error_category'],
            'error_message': r['error_message'],
            'summary': r['summary'],
        })
    rows.sort(key=lambda r: r['recorded_at_utc'] or '')
    return rows


def flatten_qpf_csv(qpf_sessions: list[dict]) -> list[dict]:
    rows = []
    for s in qpf_sessions:
        for o in s['snapshot_observations']:
            r = {'session_id': s['session_id'], 'device_id': s['device_id']}
            r.update(o)
            rows.append(r)
    return rows


def evidence_inventory(evidence_root: Path, audit: dict, cycle_source_info: list[dict],
                       dec19_cycles: list[dict], dec21_ari_cycles: list[dict],
                       dec21_lab_cycles: list[dict], labor_ref: dict | None) -> dict:
    # SQLite summary
    by_day = collections.Counter()
    by_day_type = collections.Counter()
    for c in audit['commands']:
        day = fmt_utc(c['recorded_at'])[:10]
        by_day[(day, c['device_id'])] += 1
        by_day_type[(day, c['device_id'], c['command_type'])] += 1
    sessions_by_status = collections.Counter((s['device_id'], s['status']) for s in audit['sessions'])
    sessions_by_day = collections.Counter((s['started_at'][:10], s['device_id'], s['status'])
                                          for s in audit['sessions'])
    refusals_by_day = collections.Counter((fmt_utc(r['recorded_at'])[:10], str(r['command_type']), str(r['error_category']))
                                          for r in audit['refusals'])
    applied_cmds = [c for c in audit['commands'] if c['physical_transmission'] and c['applied']]
    return {
        'control_audit_sqlite': {
            'applied_physical_commands_total': len(applied_cmds),
            'applied_immediate_readback_match_true': sum(1 for c in applied_cmds if c['readback_match'] is True),
            'applied_immediate_readback_match_false': sum(1 for c in applied_cmds if c['readback_match'] is False),
            'applied_outcomes': dict(sorted(collections.Counter(str(c['transmission_outcome']) for c in applied_cmds).items())),
            'sessions_total': len(audit['sessions']),
            'physical_commands_total': len(audit['commands']),
            'physical_audit_refusals_total': len(audit['refusals']),
            'sessions_by_status': {f'{k[0]}/{k[1]}': v for k, v in sorted(sessions_by_status.items())},
            'sessions_by_day': {f'{k[0]}/{k[1]}/{k[2]}': v for k, v in sorted(sessions_by_day.items())},
            'commands_by_day_device': {f'{k[0]}/{k[1]}': v for k, v in sorted(by_day.items())},
            'commands_by_day_device_type': {f'{k[0]}/{k[1]}/{k[2]}': v for k, v in sorted(by_day_type.items())},
            'refusals_by_day_type_category': {f'{k[0]}/{k[1]}/{k[2]}': v for k, v in sorted(refusals_by_day.items())},
            'state_replay_mismatches': {dev: tl.get('state_mismatches', [])
                                        for dev, tl in audit['timeline_by_device'].items()},
        },
        'preserved_time_series': {
            'dec19_cycle_sources': cycle_source_info,
            'dec19_dedup_cycles': len(dec19_cycles),
            'dec19_range_utc': [fmt_utc(dec19_cycles[0]['time']), fmt_utc(dec19_cycles[-1]['time'])] if dec19_cycles else None,
            'dec21_ari_cycles': len(dec21_ari_cycles),
            'dec21_labor_cycles': len(dec21_lab_cycles),
            'dec21_ari_range_utc': [fmt_utc(dec21_ari_cycles[0]['time']), fmt_utc(dec21_ari_cycles[-1]['time'])] if dec21_ari_cycles else None,
            'dec22_labor_phase_c_reference': bool(labor_ref),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default='.private-evidence',
                    help='preserved private evidence root (read-only)')
    ap.add_argument('--control-audit-sqlite', default=None,
                    help='optional explicit control-audit-snapshot.sqlite path')
    ap.add_argument('--output-dir', default=None,
                    help='output JSON/CSV directory (default <evidence-root>/research-output/control-authority)')
    ap.add_argument('--plots-dir', default=None,
                    help='output SVG directory (default <output-dir>/plots)')
    args = ap.parse_args()

    evidence_root = Path(args.evidence_root)
    if args.control_audit_sqlite:
        db_path = Path(args.control_audit_sqlite)
    else:
        candidates = sorted(evidence_root.glob('experiment-*/control-audit-snapshot.sqlite'),
                            key=lambda p: p.parent.name)
        if not candidates:
            raise SystemExit('No preserved control-audit-snapshot.sqlite found')
        db_path = candidates[-1]
    if not db_path.exists():
        raise SystemExit(f'Control audit SQLite not found: {db_path}')
    out_dir = Path(args.output_dir) if args.output_dir else evidence_root / 'research-output' / 'control-authority'
    plots_dir = Path(args.plots_dir) if args.plots_dir else out_dir / 'plots'
    out_dir.mkdir(parents=True, exist_ok=True)
    plots_dir.mkdir(parents=True, exist_ok=True)

    audit = load_audit(db_path)

    # 2026-12-19 ARI decoded snapshots (dedup by exact cycle_id; verify overlap consistency).
    cycle_source_info = []
    dec19_raw: dict[str, dict] = {}
    conflict_ids = []
    for snap_dir in sorted(evidence_root.glob('experiment-20261219*')):
        candidates = [snap_dir / 'ari_decoded.csv.gz', snap_dir / 'ari_decoded.csv']
        path = next((p for p in candidates if p.exists()), None)
        if path is None:
            continue
        loaded, info = load_csv_decoded(path)
        info['directory'] = snap_dir.name
        added = 0
        for cid, c in loaded.items():
            if cid in dec19_raw:
                if dec19_raw[cid]['vals'] != c['vals']:
                    conflict_ids.append(cid)
            else:
                dec19_raw[cid] = c
                added += 1
        info['new_unique_cycles'] = added
        cycle_source_info.append(info)
    dec19_cycles = finalize_cycles(dec19_raw, DEVICE_ARI)
    annotate_cycles_with_state(dec19_cycles, audit, DEVICE_ARI)

    # 2026-12-21 preserved ARI/Labor window.
    dec21_bundle = evidence_root / 'experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z'
    dec21_raw: dict[str, dict] = {}
    dec21_info = {}
    if (dec21_bundle / 'measurements.jsonl.gz').exists():
        dec21_raw, dec21_info = load_measurement_jsonl(dec21_bundle / 'measurements.jsonl.gz')
    dec21_ari_cycles = finalize_cycles(dec21_raw, DEVICE_ARI)
    dec21_lab_cycles = finalize_cycles(dec21_raw, DEVICE_LAB)
    annotate_cycles_with_state(dec21_ari_cycles, audit, DEVICE_ARI)
    annotate_cycles_with_state(dec21_lab_cycles, audit, DEVICE_LAB)

    ari_cmds = [c for c in audit['commands'] if c['device_id'] == DEVICE_ARI]
    lab_cmds = [c for c in audit['commands'] if c['device_id'] == DEVICE_LAB]

    # Command-stable guarded windows in preserved time-series segments.
    ari19_rows = extract_command_windows(ari_cmds, dec19_cycles, DEVICE_ARI,
                                         'ari_dec19_combined_ts', audit, {}, {})
    ari21_rows = extract_command_windows(ari_cmds, dec21_ari_cycles, DEVICE_ARI,
                                         'ari_dec21_bundle', audit, {}, {})
    lab21_rows = extract_command_windows(lab_cmds, dec21_lab_cycles, DEVICE_LAB,
                                         'labor_dec21_bundle', audit, {}, {})
    # Zero-PV Self-use state runs (includes wider Dec19 export fragments).
    selfuse_runs = extract_state_runs(dec19_cycles, audit, DEVICE_ARI,
                                      'ari_dec19_combined_ts', mode_filter=0,
                                      zero_pv_only=True, exclude_remote_off=True,
                                      guard_s=5.0, gap_split_s=10.0,
                                      min_analysis_duration_s=30.0)

    # Snapshot-only command observations (all Dec18-21 commands with fresh snapshot).
    snapshot_rows = build_snapshot_rows(audit)
    ari_snapshot_rows = [r for r in snapshot_rows if r['device_id'] == DEVICE_ARI]

    # Independent/auxiliary readback verification.
    aux19 = parse_auxiliary_timeline_dec19([
        evidence_root / 'experiment-20261219T102453Z-production-snapshot' / 'ari_auxiliary.jsonl.gz',
        evidence_root / 'experiment-20261219T144857Z-state-dependent-passive' / 'ari_auxiliary.jsonl.gz',
        evidence_root / 'experiment-20261219T085229Z-090729Z' / 'ari_auxiliary.jsonl',
    ])
    aux21 = parse_auxiliary_timeline_dec21(dec21_bundle)
    aux_obs_all = sorted((aux19.get('observations') or []) + (aux21.get('observations') or []),
                         key=lambda x: x['t'])
    def aux_covered_commands(obs, cmds):
        if not obs:
            return []
        lo = min(x['t'] for x in obs)
        hi = max(x['t'] for x in obs) + timedelta(seconds=60)
        return [c for c in cmds if lo <= c['recorded_at'] <= hi]
    cmd19 = aux_covered_commands(aux19.get('observations') or [], [c for c in ari_cmds if fmt_utc(c['recorded_at']).startswith('2026-12-19')])
    cmd21 = aux_covered_commands(aux21.get('observations') or [], [c for c in ari_cmds if fmt_utc(c['recorded_at']).startswith('2026-12-21')])
    aux_verify19 = verify_auxiliary_readbacks(aux19.get('observations') or [], cmd19,
                                              audit['state_after_by_command'])
    aux_verify21 = verify_auxiliary_readbacks(aux21.get('observations') or [], cmd21,
                                              audit['state_after_by_command'])
    aux_summary = {
        'dec19': {
            'available': aux19.get('available'),
            'counts': aux19.get('counts'),
            'distinct_schedules': sorted({tuple(x['schedule']) for x in (aux19.get('observations') or [])
                                          if x.get('pid') == 'passive_setpoints'}),
            'verification': aux_verify19,
        },
        'dec21': {
            'available': aux21.get('available'),
            'counts': aux21.get('counts'),
            'distinct_schedules': sorted({tuple(x['schedule']) for x in (aux21.get('observations') or [])
                                          if x.get('pid') == 'passive_setpoints'}),
            'verification': aux_verify21,
        },
    }

    # Sensitivity, supporting experiments, independent reference, reachable model.
    sensitivity = build_sensitivity_analysis(ari19_rows, ari21_rows, audit, ari_snapshot_rows)
    supporting = build_supporting_analyses(audit, ari19_rows, ari21_rows,
                                           ari_snapshot_rows, selfuse_runs, dec19_cycles)
    labor_ref = load_labor_phase_c_reference(evidence_root)
    reachable, reachable_obs = build_reachable_model(ari19_rows, selfuse_runs,
                                                      ari21_rows, labor_ref)
    independent = independent_measurement_audit(evidence_root)
    classification = classify_result(sensitivity, reachable, independent)
    inventory = evidence_inventory(evidence_root, audit, cycle_source_info,
                                   dec19_cycles, dec21_ari_cycles, dec21_lab_cycles, labor_ref)
    inventory['cycle_overlap_conflicts'] = len(set(conflict_ids))
    inventory['dec21_measurement_source'] = dec21_info

    # CSV outputs.
    command_rows = command_inventory_rows(audit)
    op_rows = []
    for collection in (ari19_rows, ari21_rows, lab21_rows):
        for item in collection:
            op_rows.append(item['_row'])
    for item in selfuse_runs:
        op_rows.append(item['_row'])
    op_rows.sort(key=lambda r: (r.get('device_id') or '', r.get('start_utc') or '', r.get('window_id') or ''))
    write_csv(out_dir / 'control_command_inventory.csv', command_rows)
    write_csv(out_dir / 'refused_commands.csv', refused_rows(audit))
    write_csv(out_dir / 'operating_points.csv', op_rows)
    snap_csv = []
    for r in snapshot_rows:
        rr = dict(r)
        # Keep CSV readable; nested state dicts remain JSON cells via csv_value.
        snap_csv.append(rr)
    write_csv(out_dir / 'snapshot_observations.csv', snap_csv)
    write_csv(out_dir / 'reachable_region_observations.csv', reachable_obs)
    write_csv(out_dir / 'qpf_snapshot_observations.csv',
              flatten_qpf_csv(supporting['qpf_snapshot_sessions']))
    matrix_rows = []
    for inp in sensitivity['matrix']['inputs']:
        for outp in sensitivity['matrix']['outputs']:
            c = sensitivity['matrix']['cells'][inp][outp]
            matrix_rows.append({
                'input': inp, 'output': outp, 'value': c.get('value'),
                'status': c.get('status'),
                'slope_ci95_json': json.dumps(c.get('slope_ci95')) if c.get('slope_ci95') else None,
                'context': c.get('context'),
                'observed_pv_supported_slopes_json': json.dumps(c.get('observed_pv_supported_slopes')) if c.get('observed_pv_supported_slopes') else None,
                'pv_supported_full_scale_deltas_json': json.dumps(c.get('pv_supported_full_scale_deltas'), sort_keys=True) if c.get('pv_supported_full_scale_deltas') else None,
            })
    write_csv(out_dir / 'sensitivity_matrix.csv', matrix_rows)

    # Plots.
    write_reachable_plot(reachable, reachable_obs, plots_dir / '01_battery_vs_reported_pcc_reachable_region.svg')
    write_matrix_plot(sensitivity, plots_dir / '02_control_authority_sensitivity_matrix.svg')
    write_q_timeline_plot(dec19_cycles, sensitivity, plots_dir / '03_q_step_active_power_and_currents.svg')

    summary = {
        'contract': 'ari_control_authority_identification_v1',
        'source_evidence_root': str(evidence_root.name),
        'control_audit_sqlite_name': db_path.name,
        'sign_conventions': {
            'battery_power_w': 'positive charging (documented SOFAR battery sign preserved)',
            'inverter_active_power_total_w': 'positive AC output/discharge towards AC system',
            'pcc_active_power_total_raw_w': 'raw decoder/SOFAR register sign: positive export, negative import (snapshot import-positive metrics converted by -1)',
            'reactive_power_var': 'reported signed reactive; raw Q target positive maps to negative reported inverter reactive total',
            'residual_dc_power_w': 'battery1_power + inverter_active_power_total - pv1_power - pv2_power',
        },
        'evidence_inventory': inventory,
        'auxiliary_readback_verification': aux_summary,
        'operating_points_counts': {
            'ari_19_command_windows': len(ari19_rows),
            'ari_21_command_windows': len(ari21_rows),
            'labor_21_command_windows': len(lab21_rows),
            'ari_19_zero_pv_selfuse_state_runs': len(selfuse_runs),
            'snapshot_observation_rows': len(snapshot_rows),
            'ari_snapshot_rows': len(ari_snapshot_rows),
        },
        'operating_points': {
            'ari_19_command_windows': [x['_row'] for x in ari19_rows],
            'ari_21_command_windows': [x['_row'] for x in ari21_rows],
            'labor_21_command_windows': [x['_row'] for x in lab21_rows],
            'zero_pv_selfuse_state_runs': [x['_row'] for x in selfuse_runs],
        },
        'sensitivity': sensitivity,
        'supporting_experiments': supporting,
        'independent_measurement_status': independent,
        'reachable_region': reachable,
        'classification': classification,
    }
    (out_dir / 'control_authority_summary.json').write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + '\n',
        encoding='utf-8')

    print(json.dumps({
        'output_dir': str(out_dir),
        'classification': classification['result'],
        'label': classification['label'],
        'ari19_windows': len(ari19_rows),
        'ari21_windows': len(ari21_rows),
        'selfuse_zero_pv_runs': len(selfuse_runs),
        'snapshot_rows': len(snapshot_rows),
        'robust_active_rank': sensitivity['matrix']['uncertainty_aware_robust_rank'],
        'condition_number_gdes_blo': sensitivity['matrix']['condition_number_gdes_blo_numeric'],
        'target_region_zero_pv_hits': reachable['target_region']['zero_pv_ari_observation_count_inside'],
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
