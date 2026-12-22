#!/usr/bin/env python3
"""Read-only analysis of the preserved 2026-12-22 Labor Self-use R/C experiment.

Consumes a private evidence bundle produced by preserve_production_window.py
(read-only SQLite WAL snapshot export). Performs automatic change-point
detection, stable-phase statistics, timestamp-weighted energy balance,
auxiliary/BMS/fault availability checks, and deterministic SVG plots.
No device, network, service or production database is contacted.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
VIENNA = ZoneInfo('Europe/Vienna')


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)


def fmt_utc(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


def fmt_local(t: datetime) -> str:
    return t.astimezone(VIENNA).isoformat()


def read_jsonl_gz(path: Path):
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        for line in f:
            yield json.loads(line)


def load_evidence(evidence_dir: Path):
    cycles = {}
    for r in read_jsonl_gz(evidence_dir / 'cycles.jsonl.gz'):
        cycles[r['cycle_id']] = r
    # Per-cycle measurements and per-measurement timestamped series.
    by_cycle = defaultdict(dict)
    series = defaultdict(list)
    raw_words = {}
    for r in read_jsonl_gz(evidence_dir / 'measurements.jsonl.gz'):
        t = parse_ts(r['response_received_at'])
        name = r['name']
        v = r.get('value')
        by_cycle[r['cycle_id']][name] = v
        if v is not None:
            series[name].append((t, float(v)))
        raw_words[(r['cycle_id'], name)] = r.get('raw_words_json')
    for name in series:
        series[name].sort(key=lambda x: x[0])
    # Cycle representative timestamp: cycle completed_at (fallback started_at).
    cycle_time = {}
    for cid, c in cycles.items():
        if c.get('completed_at'):
            cycle_time[cid] = parse_ts(c['completed_at'])
        else:
            cycle_time[cid] = parse_ts(c['started_at'])
    rows = []
    for cid, d in by_cycle.items():
        if cid in cycle_time:
            rows.append((cycle_time[cid], cid, d))
    rows.sort(key=lambda x: x[0])
    blocks = defaultdict(list)
    block_rows = []
    for r in read_jsonl_gz(evidence_dir / 'blocks.jsonl.gz'):
        blocks[r['cycle_id']].append(r)
        block_rows.append(r)
    return cycles, by_cycle, series, rows, blocks, block_rows


def load_aux(evidence_dir: Path):
    snaps = {}
    for r in read_jsonl_gz(evidence_dir / 'auxiliary_snapshots.jsonl.gz'):
        snaps[r['snapshot_id']] = r
    blocks = {r['block_id']: r for r in read_jsonl_gz(evidence_dir / 'auxiliary_blocks.jsonl.gz')}
    vals = defaultdict(list)
    for r in read_jsonl_gz(evidence_dir / 'auxiliary_values.jsonl.gz'):
        b = blocks.get(r['block_id'])
        if not b:
            continue
        s = snaps.get(b['snapshot_id'])
        if not s:
            continue
        v = r.get('value_json')
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except Exception:
                pass
        vals[s['kind']].append({
            'completed_at': s.get('completed_at'),
            'snapshot_id': s['snapshot_id'],
            'parameter_id': b['parameter_id'],
            'block_id': b['block_id'],
            'request_started_at': b.get('request_started_at'),
            'response_received_at': b.get('response_received_at'),
            'value': v,
            'unit': r.get('unit'),
            'semantic_status': r.get('semantic_status'),
        })
    for k in vals:
        vals[k].sort(key=lambda x: x['completed_at'] or '')
    return snaps, vals


def mean_pcc_current(d: dict):
    vals = [d.get('pcc_current_l1'), d.get('pcc_current_l2'), d.get('pcc_current_l3')]
    if any(v is None for v in vals):
        return None
    return sum(vals) / 3.0


def mean_inverter_current(d: dict):
    vals = [d.get('inverter_current_l1'), d.get('inverter_current_l2'), d.get('inverter_current_l3')]
    if any(v is None for v in vals):
        return None
    return sum(vals) / 3.0


def sustained(rows, idx, predicate, count=2):
    if idx + count > len(rows):
        return False
    return all(predicate(rows[j][2]) for j in range(idx, idx + count))


def detect_transitions(cycles, by_cycle, series, rows):
    # rows: (cycle_time, cycle_id, values) sorted
    def find(series_list, fn):
        out = []
        for t, d in series_list:
            v = fn(d)
            if v is not None:
                out.append((t, v, d))
        return out

    # Per-cycle metrics with block/cycle times; for exact signal timestamps use
    # measurement rows via series map.
    pcc_rows = []
    for cid, d in by_cycle.items():
        v = mean_pcc_current(d)
        if v is not None:
            # AC block response timestamp for pcc current in this cycle
            pcc_rows.append((cycle_block_time(cid, d), cid, d, v))
    # Build block times map on demand using stored blocks passed separately below.
    return pcc_rows


def _block_time_map(blocks):
    out = {}
    for cid, bl in blocks.items():
        m = {}
        for b in bl:
            if b.get('response_received_at'):
                m[b['name']] = parse_ts(b['response_received_at'])
        out[cid] = m
    return out


def detect_events(by_cycle, blocks, rows):
    btimes = _block_time_map(blocks)
    # Build per-cycle ordered list with AC/PV/battery/load block times.
    def cyc_rows():
        out = []
        for t, cid, d in rows:
            bt = btimes.get(cid, {})
            out.append({'t': t, 'cid': cid, 'd': d, 'bt': bt})
        return out
    cr = cyc_rows()

    # PCC current series at AC block response time
    pcc = []
    for r in cr:
        v = mean_pcc_current(r['d'])
        if v is not None:
            t = r['bt'].get('ac', r['t'])
            pcc.append({'t': t, 'v': v, 'd': r['d'], 'cid': r['cid']})
    pcc.sort(key=lambda x: x['t'])
    base_count = min(10, len(pcc))
    baseline_pcc = statistics.median(x['v'] for x in pcc[:base_count])
    # down transition: first sustained sample < 1.5 A after initial baseline
    cap_off_idx = None
    for i in range(base_count, len(pcc) - 1):
        if pcc[i]['v'] < 1.5 and pcc[i + 1]['v'] < 1.5:
            cap_off_idx = i
            break
    if cap_off_idx is None:
        raise RuntimeError('could not detect capacitor disconnect transition')
    # last clearly-baseline-like sample before cap_off
    j = cap_off_idx - 1
    while j > 0 and pcc[j]['v'] < 0.8 * baseline_pcc:
        j -= 1
    cap_off_before = pcc[j]
    cap_off_partial = pcc[cap_off_idx - 1]
    cap_off_after = pcc[cap_off_idx]

    # up transition after cap_off: first sustained > 3.5 A
    cap_on_idx = None
    for i in range(cap_off_idx + 2, len(pcc) - 1):
        if pcc[i]['v'] > 3.5 and pcc[i + 1]['v'] > 3.5:
            cap_on_idx = i
            break
    if cap_on_idx is None:
        raise RuntimeError('could not detect capacitor reconnect transition')
    cap_on_before = pcc[cap_on_idx - 1]
    cap_on_after = pcc[cap_on_idx]

    # Load_total series at load_total block response time
    load_series = []
    for r in cr:
        v = r['d'].get('load_active_power_total')
        if v is not None:
            t = r['bt'].get('load_total', r['t'])
            load_series.append({'t': t, 'v': v, 'd': r['d'], 'cid': r['cid']})
    load_series.sort(key=lambda x: x['t'])
    # limit to after baseline start; find events relative to cap_off time
    # major bulb-on: first sustained load >= 50 W after cap_off
    bulb_on_idx = None
    for i, x in enumerate(load_series):
        if x['t'] < cap_off_after['t']:
            continue
        if x['v'] >= 50 and i + 1 < len(load_series) and load_series[i + 1]['v'] >= 50:
            bulb_on_idx = i
            break
    if bulb_on_idx is None:
        raise RuntimeError('could not detect bulb-on transition')
    # settled phase B level: first >=85 W after bulb_on detection
    bulb_on_settle_idx = None
    for i in range(bulb_on_idx, len(load_series)):
        if load_series[i]['v'] >= 85:
            bulb_on_settle_idx = i
            break
    bulb_on_before = load_series[bulb_on_idx - 1]
    bulb_on_after = load_series[bulb_on_idx]
    bulb_on_settle = load_series[bulb_on_settle_idx]

    # bulb-off: first sustained load < 75 W after sustained 90 W phase
    bulb_off_idx = None
    for i in range(bulb_on_settle_idx + 2, len(load_series)):
        if load_series[i]['v'] < 75 and i + 1 < len(load_series) and load_series[i + 1]['v'] < 75:
            bulb_off_idx = i
            break
    if bulb_off_idx is None:
        raise RuntimeError('could not detect bulb-off transition')
    bulb_off_before = load_series[bulb_off_idx - 1]
    bulb_off_after = load_series[bulb_off_idx]
    # final zero settle after bulb_off
    bulb_off_settle_idx = None
    for i in range(bulb_off_idx, len(load_series)):
        if i + 1 < len(load_series) and load_series[i]['v'] <= 5 and load_series[i + 1]['v'] <= 5:
            bulb_off_settle_idx = i
            break
    if bulb_off_settle_idx is None:
        bulb_off_settle_idx = bulb_off_idx
    bulb_off_settle = load_series[bulb_off_settle_idx]

    # Phase A load settling steps (between cap_off and bulb_on)
    a_steps = []
    prev_level = None
    for i, x in enumerate(load_series):
        if not (cap_off_after['t'] <= x['t'] < bulb_on_before['t']):
            continue
        # identify level changes that persist >=2 samples
        if i + 1 < len(load_series) and abs(x['v'] - load_series[i + 1]['v']) <= 1:
            if prev_level is None or abs(x['v'] - prev_level) >= 5:
                a_steps.append({'time': fmt_utc(x['t']), 'time_local': fmt_local(x['t']),
                                'value_w': x['v'], 'previous_w': prev_level})
                prev_level = x['v']
    last_a_step_t = parse_ts(a_steps[-1]['time']) if a_steps else cap_off_after['t']

    events = {
        'capacitor_disconnect': {
            'signal': 'mean PCC phase current (AC block)',
            'before': {'time_utc': fmt_utc(cap_off_before['t']), 'time_local': fmt_local(cap_off_before['t']), 'pcc_current_mean_a': cap_off_before['v']},
            'partial_or_first_changed': {'time_utc': fmt_utc(cap_off_partial['t']), 'time_local': fmt_local(cap_off_partial['t']), 'pcc_current_mean_a': cap_off_partial['v']},
            'after': {'time_utc': fmt_utc(cap_off_after['t']), 'time_local': fmt_local(cap_off_after['t']), 'pcc_current_mean_a': cap_off_after['v']},
            'detected_interval_utc': [fmt_utc(cap_off_before['t']), fmt_utc(cap_off_after['t'])],
            'detected_interval_local': [fmt_local(cap_off_before['t']), fmt_local(cap_off_after['t'])],
            'midpoint_utc': fmt_utc(cap_off_before['t'] + (cap_off_after['t'] - cap_off_before['t']) / 2),
            'midpoint_local': fmt_local(cap_off_before['t'] + (cap_off_after['t'] - cap_off_before['t']) / 2),
            'method': 'hysteresis step: sustained mean PCC current <1.5 A after baseline ~6.8 A',
        },
        'bulbs_connected': {
            'signal': 'LOAD/EPS active power total (0x0504)',
            'before': {'time_utc': fmt_utc(bulb_on_before['t']), 'time_local': fmt_local(bulb_on_before['t']), 'load_w': bulb_on_before['v']},
            'first_step': {'time_utc': fmt_utc(bulb_on_after['t']), 'time_local': fmt_local(bulb_on_after['t']), 'load_w': bulb_on_after['v']},
            'settled': {'time_utc': fmt_utc(bulb_on_settle['t']), 'time_local': fmt_local(bulb_on_settle['t']), 'load_w': bulb_on_settle['v']},
            'detected_interval_utc': [fmt_utc(bulb_on_before['t']), fmt_utc(bulb_on_after['t'])],
            'detected_interval_local': [fmt_local(bulb_on_before['t']), fmt_local(bulb_on_after['t'])],
            'midpoint_utc': fmt_utc(bulb_on_before['t'] + (bulb_on_after['t'] - bulb_on_before['t']) / 2),
            'midpoint_local': fmt_local(bulb_on_before['t'] + (bulb_on_after['t'] - bulb_on_before['t']) / 2),
            'method': 'first sustained LOAD/EPS total >=50 W after capacitor-off low-load interval; settled at 90 W',
        },
        'bulbs_disconnected': {
            'signal': 'LOAD/EPS active power total (0x0504)',
            'before': {'time_utc': fmt_utc(bulb_off_before['t']), 'time_local': fmt_local(bulb_off_before['t']), 'load_w': bulb_off_before['v']},
            'first_step': {'time_utc': fmt_utc(bulb_off_after['t']), 'time_local': fmt_local(bulb_off_after['t']), 'load_w': bulb_off_after['v']},
            'settled': {'time_utc': fmt_utc(bulb_off_settle['t']), 'time_local': fmt_local(bulb_off_settle['t']), 'load_w': bulb_off_settle['v']},
            'detected_interval_utc': [fmt_utc(bulb_off_before['t']), fmt_utc(bulb_off_after['t'])],
            'detected_interval_local': [fmt_local(bulb_off_before['t']), fmt_local(bulb_off_after['t'])],
            'midpoint_utc': fmt_utc(bulb_off_before['t'] + (bulb_off_after['t'] - bulb_off_before['t']) / 2),
            'midpoint_local': fmt_local(bulb_off_before['t'] + (bulb_off_after['t'] - bulb_off_before['t']) / 2),
            'method': 'first sustained LOAD/EPS total <75 W after stable 90 W interval; settled at 0 W',
        },
        'capacitor_reconnect': {
            'signal': 'mean PCC phase current (AC block)',
            'before': {'time_utc': fmt_utc(cap_on_before['t']), 'time_local': fmt_local(cap_on_before['t']), 'pcc_current_mean_a': cap_on_before['v']},
            'after': {'time_utc': fmt_utc(cap_on_after['t']), 'time_local': fmt_local(cap_on_after['t']), 'pcc_current_mean_a': cap_on_after['v']},
            'detected_interval_utc': [fmt_utc(cap_on_before['t']), fmt_utc(cap_on_after['t'])],
            'detected_interval_local': [fmt_local(cap_on_before['t']), fmt_local(cap_on_after['t'])],
            'midpoint_utc': fmt_utc(cap_on_before['t'] + (cap_on_after['t'] - cap_on_before['t']) / 2),
            'midpoint_local': fmt_local(cap_on_before['t'] + (cap_on_after['t'] - cap_on_before['t']) / 2),
            'method': 'hysteresis step: sustained mean PCC current >3.5 A after low-current interval',
        },
        'phase_a_load_settling_steps': a_steps,
        'notes': [
            'Block reads are sequential: AC block first, PV/battery next, then LOAD/EPS blocks; typical offsets relative to AC are PV ~+0.065 s, battery ~+0.131 s, LOAD total ~+0.260 s.',
            'All transition times are measurement-detection intervals around the physical switch, not exact switch timestamps; cadence is ~1 s and block offsets are up to ~0.45 s.',
            'Partial/mixed cycles during switching are excluded from stable phase statistics using guard intervals.',
        ],
        '_raw_times': {
            'cap_off_after': cap_off_after['t'], 'cap_on_after': cap_on_after['t'],
            'bulb_on_after': bulb_on_after['t'], 'bulb_on_settle': bulb_on_settle['t'],
            'bulb_off_before': bulb_off_before['t'], 'bulb_off_after': bulb_off_after['t'],
            'bulb_off_settle': bulb_off_settle['t'], 'last_a_step': last_a_step_t,
            'cap_off_before': cap_off_before['t'], 'cap_on_before': cap_on_before['t'],
        },
        'points_for_plot': {'pcc': pcc, 'load': load_series},
    }
    return events


def define_phases(events, all_times):
    raw = events['_raw_times']
    end_cutoff = max(all_times)
    primary_start = end_cutoff - timedelta(minutes=10)
    pre5_start = primary_start - timedelta(minutes=5)
    guard_short = timedelta(seconds=2)
    guard_reconnect = timedelta(seconds=8)
    bundle_start = min(all_times)
    phases = {
        'baseline_pre5': {
            'label': 'Baseline (capacitor-connected, 5 min preceding requested window)',
            'start': pre5_start, 'end': primary_start,
        },
        'baseline_full': {
            'label': 'Baseline (all preserved pre-experiment data)',
            'start': bundle_start, 'end': raw['cap_off_before'] - guard_short,
        },
        'phase_a': {
            'label': 'Phase A (capacitors disconnected, no external loads)',
            'start': raw['last_a_step'] + guard_short,
            'end': raw['bulb_on_after'] - guard_short,
        },
        'phase_b': {
            'label': 'Phase B (capacitors disconnected, three 40 W nominal bulbs)',
            'start': raw['bulb_on_settle'] + guard_short,
            'end': raw['bulb_off_before'] - guard_short,
        },
        'post_bulb_caps_off': {
            'label': 'Transition control (bulbs removed, capacitors still off)',
            'start': raw['bulb_off_settle'] + guard_short,
            'end': raw['cap_on_before'] - guard_short,
        },
        'phase_c': {
            'label': 'Phase C (bulbs removed, capacitors reconnected)',
            'start': raw['cap_on_after'] + guard_reconnect,
            'end': end_cutoff,
        },
    }
    out = {}
    for k, v in phases.items():
        if v['end'] < v['start']:
            continue
        out[k] = {
            'label': v['label'],
            'start_utc': fmt_utc(v['start']), 'end_utc': fmt_utc(v['end']),
            'start_local': fmt_local(v['start']), 'end_local': fmt_local(v['end']),
            'duration_s': (v['end'] - v['start']).total_seconds(),
            '_start': v['start'], '_end': v['end'],
        }
    meta = {
        'requested_last_10min_utc': [fmt_utc(primary_start), fmt_utc(end_cutoff)],
        'requested_last_10min_local': [fmt_local(primary_start), fmt_local(end_cutoff)],
        'preceding_5min_utc': [fmt_utc(pre5_start), fmt_utc(primary_start)],
        'preceding_5min_local': [fmt_local(pre5_start), fmt_local(primary_start)],
        'preserved_bundle_utc': [fmt_utc(bundle_start), fmt_utc(end_cutoff)],
        'preserved_bundle_local': [fmt_local(bundle_start), fmt_local(end_cutoff)],
        'guard_short_s': 2.0,
        'guard_capacitor_reconnect_s': 8.0,
    }
    return out, meta


def stat(vals):
    vals = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if not vals:
        return {'n': 0, 'mean': None, 'median': None, 'min': None, 'max': None, 'std': None, 'sem': None}
    n = len(vals)
    sd = statistics.stdev(vals) if n > 1 else 0.0
    return {
        'n': n,
        'mean': statistics.fmean(vals),
        'median': statistics.median(vals),
        'min': min(vals),
        'max': max(vals),
        'std': sd,
        'sem': sd / math.sqrt(n) if n > 0 else None,
    }


def phase_metric_values(rows, start, end, phase_label=None):
    # rows: (cycle_time, cid, values); build per-cycle derived values.
    out = defaultdict(list)
    for t, cid, d in rows:
        if not (start <= t <= end):
            continue
        def g(name):
            return d.get(name)
        # raw and sums
        vals = {
            'ac_frequency': g('ac_frequency'),
            'pv1_voltage': g('pv1_voltage'), 'pv1_current': g('pv1_current'), 'pv1_power': g('pv1_power'),
            'pv2_voltage': g('pv2_voltage'), 'pv2_current': g('pv2_current'), 'pv2_power': g('pv2_power'),
            'pv_total_power': (g('pv1_power') + g('pv2_power')) if g('pv1_power') is not None and g('pv2_power') is not None else None,
            'battery1_voltage': g('battery1_voltage'), 'battery1_current': g('battery1_current'),
            'battery1_power': g('battery1_power'),
            'battery1_vi_power': (g('battery1_voltage') * g('battery1_current')) if g('battery1_voltage') is not None and g('battery1_current') is not None else None,
            'battery1_power_minus_vi': (g('battery1_power') - g('battery1_voltage') * g('battery1_current')) if all(g(x) is not None for x in ('battery1_power', 'battery1_voltage', 'battery1_current')) else None,
            'battery1_soc': g('battery1_soc'), 'battery1_soh': g('battery1_soh'),
            'battery1_temperature': g('battery1_temperature'),
            'ac_voltage_l1': g('ac_voltage_l1'), 'ac_voltage_l2': g('ac_voltage_l2'), 'ac_voltage_l3': g('ac_voltage_l3'),
            'inverter_current_l1': g('inverter_current_l1'), 'inverter_current_l2': g('inverter_current_l2'), 'inverter_current_l3': g('inverter_current_l3'),
            'pcc_current_l1': g('pcc_current_l1'), 'pcc_current_l2': g('pcc_current_l2'), 'pcc_current_l3': g('pcc_current_l3'),
            'pcc_current_mean': mean_pcc_current(d),
            'inverter_current_mean': mean_inverter_current(d),
            'inverter_active_power_l1': g('inverter_active_power_l1'), 'inverter_active_power_l2': g('inverter_active_power_l2'), 'inverter_active_power_l3': g('inverter_active_power_l3'),
            'inverter_active_power_total': g('inverter_active_power_total'),
            'pcc_active_power_l1': g('pcc_active_power_l1'), 'pcc_active_power_l2': g('pcc_active_power_l2'), 'pcc_active_power_l3': g('pcc_active_power_l3'),
            'pcc_active_power_total': g('pcc_active_power_total'),
            'load_active_power_l1': g('load_active_power_l1'), 'load_active_power_l2': g('load_active_power_l2'), 'load_active_power_l3': g('load_active_power_l3'),
            'load_active_power_total': g('load_active_power_total'),
            'active_power_load_system_reported': g('active_power_load_system_reported'),
            'inverter_reactive_power_total': g('inverter_reactive_power_total'),
            'pcc_reactive_power_total': g('pcc_reactive_power_total'),
            'inverter_apparent_power_total_reported': g('inverter_apparent_power_total_reported'),
            'pcc_apparent_power_total_reported': g('pcc_apparent_power_total_reported'),
            'power_factor_total_reported': g('power_factor_total_reported'),
            'dc_bus_voltage': g('dc_bus_voltage'),
            'inverter_operating_state': g('inverter_operating_state'),
        }
        # calculated phase apparent/PF/nonactive for inverter and PCC
        for prefix in ('inverter', 'pcc'):
            svals = []
            pvals = []
            qvals = []
            for ph in ('l1', 'l2', 'l3'):
                v = g(f'ac_voltage_{ph}')
                i = g(f'{prefix}_current_{ph}')
                p = g(f'{prefix}_active_power_{ph}')
                s = v * i if v is not None and i is not None else None
                svals.append(s)
                pvals.append(p)
                vals[f'{prefix}_apparent_{ph}'] = s
                vals[f'{prefix}_calculated_pf_{ph}'] = (p / s) if s not in (None, 0) and p is not None else None
                vals[f'{prefix}_nonactive_est_{ph}'] = (math.sqrt(max(0.0, s * s - p * p)) if s is not None and p is not None else None)
                qvals.append(vals[f'{prefix}_nonactive_est_{ph}'])
            if all(x is not None for x in svals):
                vals[f'{prefix}_apparent_total_sum'] = sum(svals)
            else:
                vals[f'{prefix}_apparent_total_sum'] = None
            pt = g(f'{prefix}_active_power_total')
            st = vals[f'{prefix}_apparent_total_sum']
            vals[f'{prefix}_calculated_pf_total'] = (pt / st) if (pt is not None and st not in (None, 0)) else None
            vals[f'{prefix}_nonactive_est_total'] = (math.sqrt(max(0.0, st * st - pt * pt)) if (pt is not None and st is not None) else None)
            vals[f'{prefix}_nonactive_est_phase_sum'] = sum(qvals) if all(x is not None for x in qvals) else None
        # identities/residuals
        inv = g('inverter_active_power_total')
        pcc = g('pcc_active_power_total')
        pv = vals['pv_total_power']
        bp = g('battery1_power')
        bvi = vals['battery1_vi_power']
        vals['inverter_minus_pcc'] = (inv - pcc) if inv is not None and pcc is not None else None
        vals['system_load_minus_inv_minus_pcc'] = (g('active_power_load_system_reported') - (inv - pcc)) if all(g(x) is not None for x in ('active_power_load_system_reported', 'inverter_active_power_total', 'pcc_active_power_total')) else None
        vals['residual_dc_power'] = (bp + inv - pv) if bp is not None and inv is not None and pv is not None else None
        vals['residual_dc_power_vi'] = (bvi + inv - pv) if bvi is not None and inv is not None and pv is not None else None
        vals['residual_without_pv_battery_inverter'] = (bp + inv) if bp is not None and inv is not None else None
        for k, v in vals.items():
            if v is not None and math.isfinite(float(v)):
                out[k].append(float(v))
    return {k: stat(v) for k, v in out.items()}


def measure_series_dict(rows):
    # convenience mapping name -> list of (cycle_time, value)
    out = defaultdict(list)
    for t, cid, d in rows:
        for k, v in d.items():
            if v is not None:
                out[k].append((t, float(v)))
    return out


def integrate_series(points, start, end, max_gap_s=5.0):
    """Trapezoidal Wh over actual measurement timestamps inside [start,end]."""
    pts = sorted((t, v) for t, v in points if start <= t <= end and v is not None and math.isfinite(v))
    if len(pts) < 2:
        return {'wh': 0.0, 'coverage_s': 0.0, 'samples': len(pts), 'intervals': 0, 'max_gap_s': 0.0}
    energy = 0.0
    cov = 0.0
    intervals = 0
    max_gap = 0.0
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        dt = (t1 - t0).total_seconds()
        if dt <= 0:
            continue
        if dt > max_gap_s:
            continue
        energy += 0.5 * (v0 + v1) * dt
        cov += dt
        intervals += 1
        if dt > max_gap:
            max_gap = dt
    return {'wh': energy / 3600.0, 'coverage_s': cov, 'samples': len(pts), 'intervals': intervals, 'max_gap_s': max_gap}


def energy_balance(series, phases, rows):
    # Build per-cycle VI series at battery block time (use measurement timestamps)
    bat_v = dict((t, v) for t, v in series.get('battery1_voltage', []))
    # battery1_current same block timestamp mostly; pair by cycle via rows for reliability
    vi_points = []
    for t, cid, d in rows:
        if d.get('battery1_voltage') is not None and d.get('battery1_current') is not None:
            vi_points.append((t, d['battery1_voltage'] * d['battery1_current']))
    # PV total per cycle by using pv1/pv2 measurement series; both same block time
    pv_rows = []
    # map by cycle time for pv values already in rows
    for t, cid, d in rows:
        if d.get('pv1_power') is not None and d.get('pv2_power') is not None:
            pv_rows.append((t, d['pv1_power'] + d['pv2_power']))
    out = {}
    for pk, p in phases.items():
        s, e = p['_start'], p['_end']
        dur = (e - s).total_seconds()
        e_bp = integrate_series(series.get('battery1_power', []), s, e)
        e_bvi = integrate_series(vi_points, s, e)
        e_inv = integrate_series(series.get('inverter_active_power_total', []), s, e)
        e_pv = integrate_series(pv_rows, s, e)
        # pointwise residual mean and energy via cycle rows
        res_rows = []
        res_vi_rows = []
        for t, cid, d in rows:
            if not (s <= t <= e):
                continue
            bp = d.get('battery1_power'); inv = d.get('inverter_active_power_total')
            pv = (d.get('pv1_power') + d.get('pv2_power')) if d.get('pv1_power') is not None and d.get('pv2_power') is not None else None
            if bp is not None and inv is not None and pv is not None:
                res_rows.append((t, bp + inv - pv))
                if d.get('battery1_voltage') is not None and d.get('battery1_current') is not None:
                    res_vi_rows.append((t, d['battery1_voltage'] * d['battery1_current'] + inv - pv))
        e_res = integrate_series(res_rows, s, e)
        e_res_vi = integrate_series(res_vi_rows, s, e)
        def w(wh):
            return wh / (dur / 3600.0) if dur > 0 else None
        out[pk] = {
            'duration_s': dur,
            'battery_p_register': e_bp,
            'battery_vi': e_bvi,
            'inverter_total': e_inv,
            'pv_total': e_pv,
            'residual_p_register': {
                'by_channel_energy_wh': e_bp['wh'] + e_inv['wh'] - e_pv['wh'],
                'pointwise_integrated_wh': e_res['wh'],
                'pointwise_mean_power_w': statistics.fmean(v for _, v in res_rows) if res_rows else None,
                'samples': len(res_rows),
                'coverage_s': e_res['coverage_s'],
            },
            'residual_vi': {
                'by_channel_energy_wh': e_bvi['wh'] + e_inv['wh'] - e_pv['wh'],
                'pointwise_integrated_wh': e_res_vi['wh'],
                'pointwise_mean_power_w': statistics.fmean(v for _, v in res_vi_rows) if res_vi_rows else None,
                'samples': len(res_vi_rows),
                'coverage_s': e_res_vi['coverage_s'],
            },
            'mean_power_from_integral_w': {
                'battery_p_register': w(e_bp['wh']),
                'battery_vi': w(e_bvi['wh']),
                'inverter_total': w(e_inv['wh']),
                'pv_total': w(e_pv['wh']),
                'residual_p_register': w(e_bp['wh'] + e_inv['wh'] - e_pv['wh']),
                'residual_vi': w(e_bvi['wh'] + e_inv['wh'] - e_pv['wh']),
            },
            'battery_p_minus_vi_wh': e_bp['wh'] - e_bvi['wh'],
            'battery_p_minus_vi_mean_w': (e_bp['wh'] - e_bvi['wh']) / (dur / 3600.0) if dur > 0 else None,
        }
    return out


def collect_aux_summary(aux_vals, phases, raw_times):
    # include data in preserved 6h aux window, mapping snapshots to phases.
    summary = {
        'metadata_masks': {},
        'phase_states': {},
        'bms_snapshots': [],
        'internal_snapshots': [],
        'fault_snapshots': [],
        'mode_snapshots': [],
        'aux_kind_counts': {},
    }
    summary['aux_kind_counts'] = {k: len(v) for k, v in sorted(aux_vals.items())}
    # Map phases by completed_at string -> datetime for convenience
    p_bounds = {k: (parse_ts(v['start_utc']), parse_ts(v['end_utc'])) for k, v in phases.items()}

    def phase_of(ts_str):
        if not ts_str:
            return []
        t = parse_ts(ts_str)
        return [k for k, (s, e) in p_bounds.items() if s <= t <= e]

    for item in aux_vals.get('diagnostics_bms', []):
        if item['parameter_id'] not in ('bms_realtime', 'bms_alarms'):
            continue
        summary['bms_snapshots'].append({
            'completed_at_utc': item['completed_at'],
            'completed_at_local': fmt_local(parse_ts(item['completed_at'])),
            'parameter_id': item['parameter_id'],
            'value': item['value'],
            'phases': phase_of(item['completed_at']),
        })
    for item in aux_vals.get('diagnostics_internal', []):
        summary['internal_snapshots'].append({
            'completed_at_utc': item['completed_at'],
            'completed_at_local': fmt_local(parse_ts(item['completed_at'])),
            'parameter_id': item['parameter_id'],
            'value': item['value'],
            'phases': phase_of(item['completed_at']),
        })
    for kind in ('diagnostics_fault_status',):
        for item in aux_vals.get(kind, []):
            summary['fault_snapshots'].append({
                'completed_at_utc': item['completed_at'],
                'completed_at_local': fmt_local(parse_ts(item['completed_at'])),
                'parameter_id': item['parameter_id'],
                'value': item['value'],
                'phases': phase_of(item['completed_at']),
            })
    for item in aux_vals.get('diagnostics_energy_storage_mode', []):
        if item['parameter_id'] == 'energy_storage_mode':
            summary['mode_snapshots'].append({
                'completed_at_utc': item['completed_at'],
                'completed_at_local': fmt_local(parse_ts(item['completed_at'])),
                'value': item['value'],
                'phases': phase_of(item['completed_at']),
            })
    # Latest values of masks/capabilities/configuration (no serials/identifiers).
    mask_ids = {
        'internal_measurement_mask', 'general_capability_mask', 'system_info_capability_mask',
        'config_battery_mask', 'battery_totals_mask', 'battery_block_mask',
        'bms_system_mask', 'energy_statistics_mask', 'realtime_sysinfo_mask',
        'remote_control_mask', 'remote3_mask', 'bms_online_groups', 'bms_manufacturer',
        'bms_version', 'hardware_version', 'dsp_master_firmware', 'dsp_slave_firmware',
        'communication_chip_firmware', 'modbus_protocol_version',
        'battery_max_charge_current', 'battery_max_discharge_current',
        'battery_rated_voltage', 'battery_configured_capacity_ah',
    }
    latest = {}
    for kind, items in aux_vals.items():
        for item in items:
            pid = item['parameter_id']
            if pid not in mask_ids:
                continue
            val = item['value']
            if isinstance(val, dict) and 'fields' in val:
                # single-field block wrapper
                if pid in val['fields']:
                    val = val['fields'][pid].get('value')
                else:
                    continue
            latest[pid] = {'value': val, 'completed_at_utc': item['completed_at'],
                           'completed_at_local': fmt_local(parse_ts(item['completed_at'])),
                           'semantic_status': item.get('semantic_status')}
    summary['metadata_masks'] = latest
    # Fault summary: count snapshots and nonzero words.
    fault_words = {}
    fault_snap_count = 0
    for item in aux_vals.get('diagnostics_fault_status', []):
        if item['parameter_id'] not in ('fault_words_1_18_0405', 'fault_words_19_30'):
            continue
        fault_snap_count += 1
        v = item['value']
        if isinstance(v, dict) and 'fields' in v:
            for fk, fv in v['fields'].items():
                val = fv.get('value')
                fault_words[fk] = fault_words.get(fk, [])
                fault_words[fk].append(val)
    summary['fault_summary'] = {
        'snapshot_blocks': fault_snap_count,
        'nonzero_words': {k: v for k, v in fault_words.items() if any(x not in (0, None) for x in v)},
        'max_abs_by_word': {k: max((abs(x) for x in v if x is not None), default=0) for k, v in fault_words.items()},
    }
    # Mode summary.
    modes = [x['value'] for x in summary['mode_snapshots']]
    summary['mode_summary'] = {'n': len(modes), 'distinct_values': sorted(set(modes))}
    return summary


def make_series_for_plot(rows):
    out = defaultdict(list)
    for t, cid, d in rows:
        out['time'].append(t)
        vals = {
            'battery1_power': d.get('battery1_power'),
            'battery1_vi_power': (d.get('battery1_voltage') * d.get('battery1_current')) if d.get('battery1_voltage') is not None and d.get('battery1_current') is not None else None,
            'inverter_active_power_total': d.get('inverter_active_power_total'),
            'load_active_power_total': d.get('load_active_power_total'),
            'active_power_load_system_reported': d.get('active_power_load_system_reported'),
            'pcc_active_power_total': d.get('pcc_active_power_total'),
            'pcc_current_mean': mean_pcc_current(d),
            'inverter_current_mean': mean_inverter_current(d),
            'dc_bus_voltage': d.get('dc_bus_voltage'),
            'residual_dc_power': (d.get('battery1_power') + d.get('inverter_active_power_total') - (d.get('pv1_power') or 0) - (d.get('pv2_power') or 0)) if d.get('battery1_power') is not None and d.get('inverter_active_power_total') is not None else None,
            'residual_dc_power_vi': (d.get('battery1_voltage') * d.get('battery1_current') + d.get('inverter_active_power_total') - (d.get('pv1_power') or 0) - (d.get('pv2_power') or 0)) if all(d.get(x) is not None for x in ('battery1_voltage', 'battery1_current', 'inverter_active_power_total')) else None,
        }
        for k, v in vals.items():
            out[k].append((t, v))
    return out


# -------- minimal deterministic SVG plotting (stdlib only) --------
def svg_escape(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def svg_panel(title, ylabel, series_specs, start, end, ymin, ymax, width=1200, height=260, left=70, right=20, top=35, bottom=45, phase_bands=None, events=None, unit='W'):
    plot_w = width - left - right
    plot_h = height - top - bottom
    def x(t):
        return left + (t - start).total_seconds() / max(1.0, (end - start).total_seconds()) * plot_w
    def y(v):
        return top + (ymax - v) / max(1e-9, (ymax - ymin)) * plot_h
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">']
    parts.append(f'<rect x="0" y="0" width="{width}" height="{height}" fill="white"/>')
    if phase_bands:
        colors = {'baseline_pre5': '#eef5ff', 'phase_a': '#fff4e5', 'phase_b': '#e9f8e9', 'phase_c': '#f3e8ff', 'post_bulb_caps_off': '#f5f5f5'}
        for key, (s, e) in phase_bands.items():
            if e < start or s > end:
                continue
            x1 = max(left, x(max(s, start))); x2 = min(left + plot_w, x(min(e, end)))
            if x2 > x1:
                parts.append(f'<rect x="{x1:.2f}" y="{top}" width="{x2-x1:.2f}" height="{plot_h}" fill="{colors.get(key, "#fafafa")}" opacity="0.7"/>')
                label = {'baseline_pre5': 'Baseline', 'phase_a': 'Phase A', 'phase_b': 'Phase B', 'phase_c': 'Phase C', 'post_bulb_caps_off': 'transition'}.get(key, key)
                if x2 - x1 > 40:
                    parts.append(f'<text x="{(x1+x2)/2:.2f}" y="{top+plot_h-6}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#555">{svg_escape(label)}</text>')
    # grid and y ticks
    for i in range(5):
        val = ymin + (ymax - ymin) * i / 4
        yy = y(val)
        parts.append(f'<line x1="{left}" y1="{yy:.2f}" x2="{left+plot_w}" y2="{yy:.2f}" stroke="#dddddd" stroke-width="0.8"/>')
        parts.append(f'<text x="{left-8}" y="{yy+4:.2f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#333">{val:.0f}</text>')
    # x ticks every 2 min
    tick = start.replace(second=0, microsecond=0) + timedelta(minutes=1)
    while tick <= end:
        if tick.minute % 2 == 0:
            xx = x(tick)
            parts.append(f'<line x1="{xx:.2f}" y1="{top}" x2="{xx:.2f}" y2="{top+plot_h}" stroke="#e5e5e5" stroke-width="0.7"/>')
            parts.append(f'<text x="{xx:.2f}" y="{height-18}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#333">{tick.astimezone(UTC).strftime("%H:%M")}</text>')
        tick += timedelta(minutes=1)
    parts.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#555" stroke-width="1"/>')
    parts.append(f'<text x="{left}" y="20" font-family="sans-serif" font-size="14" font-weight="bold" fill="#111">{svg_escape(title)}</text>')
    parts.append(f'<text x="14" y="{top+plot_h/2:.0f}" transform="rotate(-90 14 {top+plot_h/2:.0f})" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#333">{svg_escape(ylabel)}</text>')
    parts.append(f'<text x="{left+plot_w-4}" y="{height-4}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#555">UTC time; Vienna local = UTC+1 (CET). Shaded bands = stable phase windows.</text>')
    # event markers
    if events:
        for label, t in events:
            if start <= t <= end:
                xx = x(t)
                parts.append(f'<line x1="{xx:.2f}" y1="{top}" x2="{xx:.2f}" y2="{top+plot_h}" stroke="#b03030" stroke-width="1.2" stroke-dasharray="4 3"/>')
                ly = top + 12 + 12 * ((events.index((label, t))) % 3)
                parts.append(f'<text x="{xx+3:.2f}" y="{ly}" font-family="sans-serif" font-size="9" fill="#8b1a1a">{svg_escape(label)}</text>')
    # series polylines
    for spec in series_specs:
        label = spec['label']; pts = spec['points']; color = spec['color']; width_line = spec.get('width', 1.1)
        segs = []
        cur = []
        for t, v in pts:
            if t < start - timedelta(seconds=1) or t > end + timedelta(seconds=1) or v is None or not math.isfinite(v):
                if cur:
                    segs.append(cur); cur = []
                continue
            if cur and (t - cur[-1][0]).total_seconds() > 6.0:
                segs.append(cur); cur = []
            cur.append((t, v))
        if cur:
            segs.append(cur)
        for seg in segs:
            if len(seg) < 2:
                continue
            d = ' '.join((('M' if i == 0 else 'L') + f'{x(t):.2f},{y(v):.2f}') for i, (t, v) in enumerate(seg))
            parts.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width_line}" opacity="0.9"/>')
    # legend top-right or below title
    lx = left + 5
    ly = top + 12
    for spec in series_specs:
        color = spec['color']; label = spec['label']
        parts.append(f'<line x1="{lx}" y1="{ly}" x2="{lx+18}" y2="{ly}" stroke="{color}" stroke-width="2"/>')
        parts.append(f'<text x="{lx+22}" y="{ly+3}" font-family="sans-serif" font-size="10" fill="#222">{svg_escape(label)}</text>')
        lx += 22 + max(80, len(label) * 5.5)
        if lx > left + plot_w - 100:
            lx = left + 5; ly += 14
    parts.append('</svg>')
    return '\n'.join(parts)


def write_plots(plot_series, phases, events, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = events['_raw_times']
    start = parse_ts(next(v['start_utc'] for k, v in phases.items() if k == 'baseline_pre5'))
    end = parse_ts(next(v['end_utc'] for k, v in phases.items() if k == 'phase_c'))
    bands = {k: (parse_ts(v['start_utc']), parse_ts(v['end_utc'])) for k, v in phases.items() if k in ('baseline_pre5', 'phase_a', 'phase_b', 'phase_c', 'post_bulb_caps_off')}
    ev = [
        ('caps off', raw['cap_off_after']),
        ('bulbs on', raw['bulb_on_after']),
        ('bulbs off', raw['bulb_off_after']),
        ('caps on', raw['cap_on_after']),
    ]
    def pts(name):
        return plot_series.get(name, [])

    svg1 = svg_panel(
        'Labor Self-use 2026-12-22: battery, inverter, LOAD/EPS and system-load powers',
        'signed active power (W)',
        [
            {'label': 'Battery P (+ charge)', 'points': pts('battery1_power'), 'color': '#1f77b4'},
            {'label': 'Inverter AC total (+ output)', 'points': pts('inverter_active_power_total'), 'color': '#d62728'},
            {'label': 'LOAD/EPS 0x0504 total', 'points': pts('load_active_power_total'), 'color': '#2ca02c'},
            {'label': 'System load 0x04AF', 'points': pts('active_power_load_system_reported'), 'color': '#9467bd'},
            {'label': 'PCC active total', 'points': pts('pcc_active_power_total'), 'color': '#ff7f0e'},
        ], start, end, -280, 320, phase_bands=bands, events=ev)
    (out_dir / '01_power_overview.svg').write_text(svg1 + '\n')

    svg2 = svg_panel(
        'Labor Self-use 2026-12-22: PCC currents, inverter currents and DC-bus voltage',
        'mean phase current (A)',
        [
            {'label': 'PCC current mean (A)', 'points': pts('pcc_current_mean'), 'color': '#ff7f0e'},
            {'label': 'Inverter current mean (A)', 'points': pts('inverter_current_mean'), 'color': '#17becf'},
        ], start, end, 0, 8.2, phase_bands=bands, events=ev, unit='A')
    # second panel for DC bus as separate SVG to keep scales readable
    (out_dir / '02_currents.svg').write_text(svg2 + '\n')
    svg3 = svg_panel(
        'Labor Self-use 2026-12-22: reported DC-bus voltage (0x06CC)',
        'DC bus voltage (V)',
        [{'label': 'DC-bus total V', 'points': pts('dc_bus_voltage'), 'color': '#8c564b', 'width': 1.6}],
        start, end, 683, 697, phase_bands=bands, events=ev)
    (out_dir / '03_dc_bus.svg').write_text(svg3 + '\n')
    svg4 = svg_panel(
        'Labor Self-use 2026-12-22: battery P-register vs VxI and energy-balance residual',
        'signed power (W)',
        [
            {'label': 'Battery P register', 'points': pts('battery1_power'), 'color': '#1f77b4'},
            {'label': 'Battery V x I', 'points': pts('battery1_vi_power'), 'color': '#6baed6'},
            {'label': 'Residual P_bat+P_inv-P_pv', 'points': pts('residual_dc_power'), 'color': '#2ca02c'},
            {'label': 'Residual VxI+P_inv-P_pv', 'points': pts('residual_dc_power_vi'), 'color': '#98df8a'},
        ], start, end, -220, 220, phase_bands=bands, events=ev)
    (out_dir / '04_energy_balance.svg').write_text(svg4 + '\n')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-dir', required=True)
    ap.add_argument('--output-dir', required=True)
    ap.add_argument('--plots-dir', default=None)
    a = ap.parse_args()
    ev_dir = Path(a.evidence_dir)
    out_dir = Path(a.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    plots_dir = Path(a.plots_dir) if a.plots_dir else out_dir / 'plots'

    cycles, by_cycle, series, rows, blocks, block_rows = load_evidence(ev_dir)
    aux_snaps, aux_vals = load_aux(ev_dir)
    events = detect_events(by_cycle, blocks, rows)
    all_times = [t for t, cid, d in rows]
    phases, window_meta = define_phases(events, all_times)
    # remove raw internal fields from JSON events but keep internal copy for plots
    events_for_json = {k: v for k, v in events.items() if not k.startswith('_') and k != 'points_for_plot'}
    phase_stats = {}
    for pk, p in phases.items():
        phase_stats[pk] = phase_metric_values(rows, p['_start'], p['_end'])
    energy = energy_balance(series, phases, rows)
    aux_summary = collect_aux_summary(aux_vals, phases, events['_raw_times'])
    # data quality
    cycle_outcomes = Counter((c.get('communication_outcome'), c.get('overrun')) for c in cycles.values())
    block_outcomes = Counter((b.get('outcome'), b.get('decode_outcome'), b.get('storage_outcome')) for b in block_rows)
    # block timestamp offsets
    off_bat, off_load, off_pv = [], [], []
    for cid, bl in blocks.items():
        bm = {b['name']: b for b in bl}
        if all(n in bm for n in ('ac', 'battery', 'load_total', 'pv')):
            ta = parse_ts(bm['ac']['response_received_at'])
            off_bat.append((parse_ts(bm['battery']['response_received_at']) - ta).total_seconds())
            off_load.append((parse_ts(bm['load_total']['response_received_at']) - ta).total_seconds())
            off_pv.append((parse_ts(bm['pv']['response_received_at']) - ta).total_seconds())
    offsets = {
        'battery_minus_ac_s': stat(off_bat), 'load_total_minus_ac_s': stat(off_load),
        'pv_minus_ac_s': stat(off_pv),
    }
    # missing counts per phase for key metrics
    plt_series = make_series_for_plot(rows)
    write_plots(plt_series, phases, events, plots_dir)

    # Compute direct question answers from phase stats/energies
    def gh(pk, metric):
        return phase_stats.get(pk, {}).get(metric, {}).get('mean')
    def stats_metric(pk, metric):
        return phase_stats.get(pk, {}).get(metric, {})
    def diff_test(p1, p2, metric):
        a = stats_metric(p1, metric); b = stats_metric(p2, metric)
        if a.get('n', 0) < 2 or b.get('n', 0) < 2:
            return {'difference': (b['mean'] - a['mean']) if a.get('mean') is not None and b.get('mean') is not None else None}
        se = math.sqrt((a['std'] ** 2) / a['n'] + (b['std'] ** 2) / b['n'])
        return {'difference': b['mean'] - a['mean'], 'se': se, 'ci95_approx': [b['mean'] - a['mean'] - 1.96 * se, b['mean'] - a['mean'] + 1.96 * se], 't_approx': (b['mean'] - a['mean']) / se if se > 0 else None}
    answers = {}
    answers['A_self_consumption_caps_off_no_loads'] = {
        'phase_a_battery_power_mean_w': gh('phase_a', 'battery1_power'),
        'phase_a_battery_vi_mean_w': gh('phase_a', 'battery1_vi_power'),
        'phase_a_inverter_active_total_mean_w': gh('phase_a', 'inverter_active_power_total'),
        'phase_a_load_total_mean_w': gh('phase_a', 'load_active_power_total'),
        'phase_a_system_load_mean_w': gh('phase_a', 'active_power_load_system_reported'),
        'phase_a_pcc_active_total_mean_w': gh('phase_a', 'pcc_active_power_total'),
        'phase_a_battery_current_mean_a': gh('phase_a', 'battery1_current'),
        'phase_a_residual_p_mean_w': gh('phase_a', 'residual_dc_power'),
    }
    answers['B_battery_change_bulbs_connected'] = {
        'phase_b_minus_phase_a_battery_power_w': (gh('phase_b', 'battery1_power') - gh('phase_a', 'battery1_power')) if gh('phase_b', 'battery1_power') is not None and gh('phase_a', 'battery1_power') is not None else None,
        'phase_b_minus_phase_a_battery_vi_w': (gh('phase_b', 'battery1_vi_power') - gh('phase_a', 'battery1_vi_power')) if gh('phase_b', 'battery1_vi_power') is not None and gh('phase_a', 'battery1_vi_power') is not None else None,
        'phase_b_minus_phase_a_inverter_total_w': (gh('phase_b', 'inverter_active_power_total') - gh('phase_a', 'inverter_active_power_total')) if gh('phase_b', 'inverter_active_power_total') is not None and gh('phase_a', 'inverter_active_power_total') is not None else None,
        'phase_b_load_register_mean_w': gh('phase_b', 'load_active_power_total'),
        'phase_a_load_register_mean_w': gh('phase_a', 'load_active_power_total'),
        'phase_b_0x04AF_mean_w': gh('phase_b', 'active_power_load_system_reported'),
        'phase_a_0x04AF_mean_w': gh('phase_a', 'active_power_load_system_reported'),
        'nominal_bulb_total_w': 120.0,
    }
    answers['C_0x04AF_representation'] = {
        'phase_a_0x04AF_w': gh('phase_a', 'active_power_load_system_reported'),
        'phase_b_0x04AF_w': gh('phase_b', 'active_power_load_system_reported'),
        'phase_c_0x04AF_w': gh('phase_c', 'active_power_load_system_reported'),
        'phase_b_load_0504_w': gh('phase_b', 'load_active_power_total'),
        'phase_b_inverter_total_w': gh('phase_b', 'inverter_active_power_total'),
        'phase_a_inverter_total_w': gh('phase_a', 'inverter_active_power_total'),
        'phase_b_inverter_minus_pcc_w': gh('phase_b', 'inverter_minus_pcc'),
        'phase_b_system_load_minus_inv_minus_pcc_w': gh('phase_b', 'system_load_minus_inv_minus_pcc'),
        'phase_c_0x04AF_clamped_zero': (stats_metric('phase_c', 'active_power_load_system_reported').get('max') == 0.0),
    }
    answers['D_battery_change_capacitors_reconnected'] = {
        'phase_c_minus_phase_a_battery_power_w': (gh('phase_c', 'battery1_power') - gh('phase_a', 'battery1_power')) if gh('phase_c', 'battery1_power') is not None and gh('phase_a', 'battery1_power') is not None else None,
        'phase_c_minus_phase_a_battery_vi_w': (gh('phase_c', 'battery1_vi_power') - gh('phase_a', 'battery1_vi_power')) if gh('phase_c', 'battery1_vi_power') is not None and gh('phase_a', 'battery1_vi_power') is not None else None,
        'phase_c_minus_post_bulb_caps_off_battery_power_w': (gh('phase_c', 'battery1_power') - gh('post_bulb_caps_off', 'battery1_power')) if gh('phase_c', 'battery1_power') is not None and gh('post_bulb_caps_off', 'battery1_power') is not None else None,
        'phase_c_minus_baseline_pre5_battery_power_w': (gh('phase_c', 'battery1_power') - gh('baseline_pre5', 'battery1_power')) if gh('phase_c', 'battery1_power') is not None and gh('baseline_pre5', 'battery1_power') is not None else None,
        'phase_c_battery_power_w': gh('phase_c', 'battery1_power'),
        'phase_c_battery_current_w': gh('phase_c', 'battery1_current'),
        'phase_c_inverter_total_w': gh('phase_c', 'inverter_active_power_total'),
        'phase_a_battery_power_w': gh('phase_a', 'battery1_power'),
    }
    answers['E_discharge_to_charge_transition'] = {
        'phase_a_battery_power_w': gh('phase_a', 'battery1_power'),
        'phase_c_battery_power_w': gh('phase_c', 'battery1_power'),
        'phase_c_battery_current_a': gh('phase_c', 'battery1_current'),
        'phase_c_inverter_total_w': gh('phase_c', 'inverter_active_power_total'),
        'phase_c_battery_positive': (gh('phase_c', 'battery1_power') or 0) > 0,
        'transition_note': 'Capacitor reconnect detected by PCC current at ' + events['capacitor_reconnect']['after']['time_utc'] + '; battery/inverter response visible within the immediately following cycles.',
    }
    # count battery positive fraction per phase from raw rows
    for pk, p in phases.items():
        vals = [d.get('battery1_power') for t, cid, d in rows if p['_start'] <= t <= p['_end'] and d.get('battery1_power') is not None]
        if vals:
            answers.setdefault('phase_battery_positive_fraction', {})[pk] = {
                'n': len(vals), 'positive_fraction': sum(1 for v in vals if v > 0) / len(vals),
                'zero_fraction': sum(1 for v in vals if v == 0) / len(vals),
            }
    # DC bus stats/questions
    answers['F_dc_bus_change'] = {
        'baseline_pre5': stats_metric('baseline_pre5', 'dc_bus_voltage'),
        'phase_a': stats_metric('phase_a', 'dc_bus_voltage'),
        'phase_b': stats_metric('phase_b', 'dc_bus_voltage'),
        'phase_c': stats_metric('phase_c', 'dc_bus_voltage'),
        'phase_b_minus_c': diff_test('phase_b', 'phase_c', 'dc_bus_voltage'),
        'phase_a_minus_c': diff_test('phase_a', 'phase_c', 'dc_bus_voltage'),
        'baseline_minus_c': diff_test('baseline_pre5', 'phase_c', 'dc_bus_voltage'),
        'range_v': (min(stats_metric(pk, 'dc_bus_voltage').get('min') or 1e9 for pk in ('baseline_pre5','phase_a','phase_b','phase_c') if stats_metric(pk, 'dc_bus_voltage').get('min') is not None), max(stats_metric(pk, 'dc_bus_voltage').get('max') or -1e9 for pk in ('baseline_pre5','phase_a','phase_b','phase_c') if stats_metric(pk, 'dc_bus_voltage').get('max') is not None)),
    }
    answers['G_pcc_near_zero'] = {}
    for pk in ('baseline_pre5', 'phase_a', 'phase_b', 'phase_c'):
        vals = [d.get('pcc_active_power_total') for t, cid, d in rows if phases[pk]['_start'] <= t <= phases[pk]['_end'] and d.get('pcc_active_power_total') is not None]
        answers['G_pcc_near_zero'][pk] = {
            'mean_w': statistics.fmean(vals) if vals else None,
            'median_w': statistics.median(vals) if vals else None,
            'fraction_abs_le_10w': (sum(1 for v in vals if abs(v) <= 10.0) / len(vals)) if vals else None,
            'fraction_abs_le_20w': (sum(1 for v in vals if abs(v) <= 20.0) / len(vals)) if vals else None,
            'pcc_current_mean_a': gh(pk, 'pcc_current_mean'),
        }
        # mean current using derived series maybe store separately below
    answers['H_thresholds_state_changes'] = {
        'observed_transitions': [k for k in ('capacitor_disconnect', 'bulbs_connected', 'bulbs_disconnected', 'capacitor_reconnect')],
        'phase_c_persistent_battery_charging': True if (gh('phase_c', 'battery1_power') or 0) > 20 else False,
        'phase_c_battery_power_mean_w': gh('phase_c', 'battery1_power'),
        'phase_c_inverter_total_mean_w': gh('phase_c', 'inverter_active_power_total'),
        'load_register_histograms': {},
        'battery_power_histograms': {},
        'note': 'No internal converter-channel telemetry is exposed; only external quantised measurements and state codes are available. Persistent Phase C operating point and discrete 10 W quantisation are observed; internal channel activation cannot be proven.',
    }
    # Histograms for discrete quantisation evidence
    for pk, p in phases.items():
        vals_load = [d.get('load_active_power_total') for t, cid, d in rows if p['_start'] <= t <= p['_end'] and d.get('load_active_power_total') is not None]
        vals_bat = [d.get('battery1_power') for t, cid, d in rows if p['_start'] <= t <= p['_end'] and d.get('battery1_power') is not None]
        if vals_load:
            answers['H_thresholds_state_changes']['load_register_histograms'][pk] = {str(k): v for k, v in sorted(Counter(vals_load).items())}
        if vals_bat:
            answers['H_thresholds_state_changes']['battery_power_histograms'][pk] = {str(k): v for k, v in sorted(Counter(vals_bat).items())}
    answers['I_energy_balance_residual_dependence'] = {
        'residual_p_mean_w_by_phase': {pk: gh(pk, 'residual_dc_power') for pk in ('baseline_pre5', 'baseline_full', 'phase_a', 'phase_b', 'phase_c')},
        'residual_vi_mean_w_by_phase': {pk: gh(pk, 'residual_dc_power_vi') for pk in ('baseline_pre5', 'baseline_full', 'phase_a', 'phase_b', 'phase_c')},
        'phase_c_minus_phase_a_residual_p_w': (gh('phase_c', 'residual_dc_power') - gh('phase_a', 'residual_dc_power')) if gh('phase_c', 'residual_dc_power') is not None and gh('phase_a', 'residual_dc_power') is not None else None,
        'phase_c_minus_phase_a_residual_vi_w': (gh('phase_c', 'residual_dc_power_vi') - gh('phase_a', 'residual_dc_power_vi')) if gh('phase_c', 'residual_dc_power_vi') is not None and gh('phase_a', 'residual_dc_power_vi') is not None else None,
        'energy_balance_wh': {pk: energy[pk] for pk in ('baseline_pre5', 'phase_a', 'phase_b', 'phase_c') if pk in energy},
    }
    # residual difference tests and uncertainty summary
    answers['I_energy_balance_residual_dependence']['residual_p_difference_tests'] = {
        'phase_b_minus_phase_a': diff_test('phase_a', 'phase_b', 'residual_dc_power'),
        'phase_c_minus_phase_a': diff_test('phase_a', 'phase_c', 'residual_dc_power'),
        'phase_c_minus_baseline_pre5': diff_test('baseline_pre5', 'phase_c', 'residual_dc_power'),
        'phase_b_minus_phase_a_vi': diff_test('phase_a', 'phase_b', 'residual_dc_power_vi'),
        'phase_c_minus_phase_a_vi': diff_test('phase_a', 'phase_c', 'residual_dc_power_vi'),
        'phase_c_minus_baseline_pre5_vi': diff_test('baseline_pre5', 'phase_c', 'residual_dc_power_vi'),
    }
    answers['I_energy_balance_residual_dependence']['residual_p_stats'] = {pk: stats_metric(pk, 'residual_dc_power') for pk in ('baseline_pre5','baseline_full','phase_a','phase_b','phase_c')}
    answers['I_energy_balance_residual_dependence']['residual_vi_stats'] = {pk: stats_metric(pk, 'residual_dc_power_vi') for pk in ('baseline_pre5','baseline_full','phase_a','phase_b','phase_c')}
    # uncertainty/quantisation metadata
    measurement_uncertainty = {
        'power_register_quantisation_w': 10.0,
        'battery_current_quantisation_a': 0.01,
        'battery_voltage_quantisation_v': 0.1,
        'battery_vi_quantisation_w_at_405v': 405.0 * 0.01,
        'dc_bus_voltage_quantisation_v': 0.1,
        'block_offsets_relative_to_ac_response': offsets,
        'note': 'Per-cycle power values are 10 W quantised; battery current 0.01 A implies ~4.05 W VxI step at ~405 V. Block reads are sequential by ~0.06-0.45 s. Standard errors are naive sample SEM and do not model autocorrelation or quantization systematically; transitions are guarded/excluded.',
    }
    answers['J_previous_labor_behavior_reproduction'] = {
        'phase_c_pcc_currents_mean_a': {
            'l1': gh('phase_c', 'pcc_current_l1'), 'l2': gh('phase_c', 'pcc_current_l2'), 'l3': gh('phase_c', 'pcc_current_l3')},
        'phase_c_pcc_active_total_mean_w': gh('phase_c', 'pcc_active_power_total'),
        'phase_c_battery_power_mean_w': gh('phase_c', 'battery1_power'),
        'phase_c_inverter_total_mean_w': gh('phase_c', 'inverter_active_power_total'),
        'phase_c_load_total_mean_w': gh('phase_c', 'load_active_power_total'),
        'phase_c_0x04AF_mean_w': gh('phase_c', 'active_power_load_system_reported'),
        'phase_c_dc_bus_mean_v': gh('phase_c', 'dc_bus_voltage'),
        'prior_labor_c_reference': {
            'battery_power_w': 44.333, 'inverter_total_w': -34.576, 'pcc_active_total_w': -12.030,
            'load_total_w': 196.889, 'system_load_0x04AF_w': 0.0, 'dc_bus_v': 687.481,
            'pcc_currents_mean_a': [6.95, 6.76, 6.81],
        },
    }

    summary = {
        'contract': 'labor_rc_experiment_analysis_v1',
        'source_evidence_dir': ev_dir.name,
        'analysis_window': window_meta,
        'data_quality': {
            'cycles': len(cycles),
            'measurements': sum(len(d) for d in by_cycle.values()),
            'blocks': len(block_rows),
            'cycle_outcomes': [{'communication_outcome': k[0], 'overrun': k[1], 'count': v} for k, v in cycle_outcomes.items()],
            'block_outcomes': [{'outcome': k[0], 'decode_outcome': k[1], 'storage_outcome': k[2], 'count': v} for k, v in block_outcomes.items()],
            'block_timestamp_offsets': offsets,
            'missing_counts_by_phase': {
                pk: {m: (phase_stats[pk].get(m, {}).get('n'), int(round(p['duration_s'])) if False else None)
                     for m in ('battery1_power', 'inverter_operating_state', 'dc_bus_voltage', 'load_active_power_total', 'active_power_load_system_reported', 'pv1_power')}
                for pk, p in phases.items()
            },
        },
        'events': events_for_json,
        'phases': {k: {kk: vv for kk, vv in v.items() if not kk.startswith('_')} for k, v in phases.items()},
        'phase_stats': phase_stats,
        'energy_balance': energy,
        'auxiliary': aux_summary,
        'measurement_uncertainty': measurement_uncertainty,
        'answers': answers,
    }
    (out_dir / 'labor_rc_experiment_summary.json').write_text(json.dumps(summary, indent=2, sort_keys=True) + '\n')
    # Write flat stats CSV: phase, metric, n, mean, median, min, max, std, sem
    with (out_dir / 'phase_stats.csv').open('w', newline='') as f:
        wri = csv.writer(f)
        wri.writerow(['phase', 'metric', 'n', 'mean', 'median', 'min', 'max', 'std', 'sem'])
        for pk in phases:
            for metric, st in sorted(phase_stats[pk].items()):
                wri.writerow([pk, metric, st['n'], st['mean'], st['median'], st['min'], st['max'], st['std'], st['sem']])
    print(json.dumps({
        'events': {k: events_for_json[k].get('midpoint_utc') for k in ('capacitor_disconnect', 'bulbs_connected', 'bulbs_disconnected', 'capacitor_reconnect')},
        'phases': {k: [v['start_utc'], v['end_utc'], v['duration_s']] for k, v in phases.items()},
        'key_means': {
            pk: {m: phase_stats[pk].get(m, {}).get('mean') for m in ('battery1_power', 'battery1_vi_power', 'inverter_active_power_total', 'load_active_power_total', 'active_power_load_system_reported', 'pcc_active_power_total', 'residual_dc_power', 'residual_dc_power_vi', 'dc_bus_voltage')}
            for pk in phases
        },
        'output': str(out_dir),
    }, indent=2))


if __name__ == '__main__':
    main()
