#!/usr/bin/env python3
"""Read-only phase-active-power, P1/P2, LOAD/EPS and ARI Self-use comparison.

Consumes preserved private evidence only:
  * the 2026-12-22 Labor Self-use R/C/capacitor bundle produced by
    preserve_production_window.py;
  * optionally, preserved ARI CSV/auxiliary snapshot exports (zero-PV,
    connected-capacitor, Self-use and Passive comparison windows).

No device, gateway, service, production database or network is contacted.
Raw words/timestamps are preserved; no values are imputed or fabricated.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import json
import math
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_labor_rc_experiment as base  # noqa: E402

UTC = timezone.utc
VIENNA = ZoneInfo('Europe/Vienna')

METRIC_NAMES = (
    'battery1_power', 'battery1_voltage', 'battery1_current', 'battery1_soc',
    'inverter_active_power_total', 'inverter_active_power_l1',
    'inverter_active_power_l2', 'inverter_active_power_l3',
    'inverter_current_l1', 'inverter_current_l2', 'inverter_current_l3',
    'pcc_active_power_total', 'pcc_active_power_l1', 'pcc_active_power_l2',
    'pcc_active_power_l3', 'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3',
    'load_active_power_total', 'load_active_power_l1', 'load_active_power_l2',
    'load_active_power_l3', 'active_power_load_system_reported',
    'active_power_external_generation_reported', 'dc_bus_voltage',
    'inverter_operating_state', 'pv1_power', 'pv2_power', 'ac_frequency',
)


def mask_value(words):
    return sum(int(w) << (16 * (3 - i)) for i, w in enumerate(words))


def mask_supports(words, mask_address, target_address):
    offset = target_address - mask_address
    return bool((mask_value(words) >> offset) & 1)


def parse_raw_words(value):
    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def read_jsonl(path):
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt', encoding='utf-8') as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def load_labor_raw(evidence_dir: Path):
    """Load decoded values plus raw words/addresses keyed by cycle and name."""
    raw = collections.defaultdict(dict)
    for row in read_jsonl(evidence_dir / 'measurements.jsonl.gz'):
        name = row['name']
        raw[row['cycle_id']][name] = {
            'value': row.get('value'),
            'raw_words': parse_raw_words(row.get('raw_words_json')),
            'raw_address': row.get('raw_address'),
            'response_received_at': row.get('response_received_at'),
        }
    return raw


def load_capability_masks(blocks):
    dc_masks = collections.Counter()
    load_masks = collections.Counter()
    for block_list in blocks.values():
        by_name = {b['name']: b for b in block_list}
        if 'ac' in by_name:
            words = parse_raw_words(by_name['ac'].get('raw_words_json'))
            if words and len(words) >= 4:
                dc_masks[tuple(words[:4])] += 1
        if 'load_mask' in by_name:
            words = parse_raw_words(by_name['load_mask'].get('raw_words_json'))
            if words and len(words) >= 4:
                load_masks[tuple(words[:4])] += 1
    ac_words = next(iter(dc_masks)) if len(dc_masks) == 1 else None
    load_words = next(iter(load_masks)) if len(load_masks) == 1 else None
    out = {
        'ac_mask_raw_histogram': [{'words': list(k), 'count': v} for k, v in dc_masks.items()],
        'load_mask_raw_histogram': [{'words': list(k), 'count': v} for k, v in load_masks.items()],
        'ac_mask_hex': f'0x{mask_value(ac_words):016X}' if ac_words else None,
        'load_mask_hex': f'0x{mask_value(load_words):016X}' if load_words else None,
        'ac_supported': {}, 'load_supported': {}, 'phase_active_capability_unsupported': None,
    }
    if ac_words:
        addrs = {
            'inverter_active_power_total': 0x0485,
            'inverter_active_power_l1': 0x048F,
            'inverter_active_power_l2': 0x049A,
            'inverter_active_power_l3': 0x04A5,
            'pcc_active_power_total': 0x0488,
            'pcc_active_power_l1': 0x0493,
            'pcc_active_power_l2': 0x049E,
            'pcc_active_power_l3': 0x04A9,
            'active_power_external_generation_reported': 0x04AE,
            'active_power_load_system_reported': 0x04AF,
        }
        out['ac_supported'] = {
            k: {'address': f'0x{a:04X}', 'supported': mask_supports(ac_words, 0x0480, a)}
            for k, a in addrs.items()
        }
        out['phase_active_capability_unsupported'] = not any(
            out['ac_supported'][k]['supported']
            for k in ('inverter_active_power_l1', 'inverter_active_power_l2', 'inverter_active_power_l3')
        )
    if load_words:
        out['load_supported'] = {
            name: {
                'address': f'0x{a:04X}',
                'supported': mask_supports(load_words, 0x0500, a),
            }
            for name, a in {
                'load_active_power_total': 0x0504,
                'load_active_power_l1': 0x050C,
                'load_active_power_l2': 0x0514,
                'load_active_power_l3': 0x051C,
            }.items()
        }
    return out


def raw_histogram(raw_by_cycle, metric):
    hist = collections.Counter()
    for by_name in raw_by_cycle.values():
        item = by_name.get(metric)
        if not item:
            continue
        words = item.get('raw_words')
        if words:
            hist[str(words[0])] += 1
    return {k: hist[k] for k in sorted(hist, key=lambda x: int(x))}


def condition_stats(rows, raw_by_cycle, start, end):
    selected = []
    for t, cid, values in rows:
        if start <= t <= end:
            selected.append((t, cid, values))
    out = {}
    for name in METRIC_NAMES:
        vals = [d[name] for _, _, d in selected if d.get(name) is not None]
        if vals:
            st = base.stat(vals)
            st['negative_count'] = sum(1 for v in vals if v < 0)
            st['zero_count'] = sum(1 for v in vals if v == 0)
            st['raw_word_histogram'] = raw_histogram(
                {cid: raw_by_cycle[cid] for _, cid, _ in selected}, name)
            out[name] = st
    derived = collections.defaultdict(list)
    raw_identity = collections.defaultdict(list)
    for _, cid, d in selected:
        if all(d.get(n) is not None for n in ('inverter_active_power_l1',
                                              'inverter_active_power_l2',
                                              'inverter_active_power_l3')):
            phases = [d['inverter_active_power_l1'], d['inverter_active_power_l2'],
                      d['inverter_active_power_l3']]
            derived['inverter_phase_sum'].append(sum(phases))
            derived['inverter_phase_abs_sum'].append(sum(abs(x) for x in phases))
            derived['inverter_phase_spread'].append(max(phases) - min(phases))
        if all(d.get(n) is not None for n in ('inverter_active_power_total',
                                              'inverter_active_power_l1',
                                              'inverter_active_power_l2',
                                              'inverter_active_power_l3')):
            psum = sum(d[f'inverter_active_power_l{i}'] for i in (1, 2, 3))
            derived['inverter_total_minus_phase_sum'].append(
                d['inverter_active_power_total'] - psum)
        if all(d.get(n) is not None for n in ('battery1_power',
                                              'inverter_active_power_total')):
            pv = (d.get('pv1_power') or 0.0) + (d.get('pv2_power') or 0.0)
            derived['residual_dc_power'].append(
                d['battery1_power'] + d['inverter_active_power_total'] - pv)
            if all(d.get(n) is not None for n in ('battery1_voltage', 'battery1_current')):
                derived['residual_dc_power_vi'].append(
                    d['battery1_voltage'] * d['battery1_current']
                    + d['inverter_active_power_total'] - pv)
        if all(d.get(n) is not None for n in ('load_active_power_l1',
                                              'load_active_power_l2',
                                              'load_active_power_l3')):
            lph = [d[f'load_active_power_l{i}'] for i in (1, 2, 3)]
            derived['load_phase_sum'].append(sum(lph))
            if d.get('load_active_power_total') is not None:
                derived['load_total_minus_phase_sum'].append(
                    d['load_active_power_total'] - sum(lph))
        if all(d.get(n) is not None for n in ('pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3')):
            derived['pcc_current_mean'].append(
                (d['pcc_current_l1'] + d['pcc_current_l2'] + d['pcc_current_l3']) / 3.0)
        if all(d.get(n) is not None for n in ('pcc_active_power_total',
                                              'inverter_active_power_total',
                                              'active_power_load_system_reported')):
            derived['pcc_minus_inv_minus_sysload'].append(
                d['pcc_active_power_total']
                - (d['inverter_active_power_total']
                   - d['active_power_load_system_reported']))
        by_name = raw_by_cycle[cid]
        if all(f'load_active_power_l{i}' in by_name for i in (1, 2, 3)):
            rp = [parse_raw_words(by_name[f'load_active_power_l{i}']['raw_words'])[0]
                  for i in (1, 2, 3)]
            if 'load_active_power_total' in by_name:
                rt = parse_raw_words(by_name['load_active_power_total']['raw_words'])[0]
                raw_identity['load_total_raw_minus_phase_sum_raw'].append(rt - sum(rp))
    for key, vals in derived.items():
        if vals:
            out[key] = base.stat(vals)
            out[key]['negative_count'] = sum(1 for v in vals if v < 0)
            out[key]['zero_count'] = sum(1 for v in vals if v == 0)
    out['_raw_load_total_vs_phase_sum'] = {
        'n': len(raw_identity['load_total_raw_minus_phase_sum_raw']),
        'mismatch_count': sum(
            1 for v in raw_identity['load_total_raw_minus_phase_sum_raw'] if v != 0),
        'difference_histogram': dict(sorted(collections.Counter(
            raw_identity['load_total_raw_minus_phase_sum_raw']).items())),
    }
    return out


def load_eps_raw_audit(blocks, rows):
    total_mismatches = []
    ac_masks = collections.Counter()
    load_masks = collections.Counter()
    per_cycle = {}
    for t, cid, _ in rows:
        by_name = {b['name']: b for b in blocks.get(cid, [])}
        if not all(f'load_l{i}' in by_name for i in (1, 2, 3)):
            continue
        rp = [parse_raw_words(by_name[f'load_l{i}']['raw_words_json'])[0] for i in (1, 2, 3)]
        rt = parse_raw_words(by_name['load_total']['raw_words_json'])[0]
        per_cycle[cid] = {'l1': rp[0], 'l2': rp[1], 'l3': rp[2], 'total': rt}
        if rt != sum(rp):
            total_mismatches.append({
                'time_utc': base.fmt_utc(t),
                'phase_raw_words': rp,
                'phase_sum_raw': sum(rp),
                'total_raw': rt,
            })
    hist = {'l1': collections.Counter(), 'l2': collections.Counter(),
            'l3': collections.Counter(), 'total': collections.Counter()}
    for item in per_cycle.values():
        for k in hist:
            hist[k][item[k]] += 1
    return {
        'cycles_with_load_blocks': len(per_cycle),
        'total_equals_sum_raw_exceptions': total_mismatches,
        'total_equals_sum_raw_exception_count': len(total_mismatches),
        'raw_word_histograms': {
            k: {str(r): hist[k][r] for r in sorted(hist[k])} for k in hist
        },
        'note': ('Each LOAD/EPS phase word is 10 W; the ARM firmware sums the three '
                 'phase words into the total at frame-parse time. L1/L2/L3 and total '
                 'are separate sequential Modbus block reads, so a DM refresh between '
                 'block reads can produce a transient total-sum mismatch.'),
    }


def transition_detail(rows, raw_by_cycle, events):
    raw = events['_raw_times']
    cap_before = raw['cap_on_before']
    cap_after = raw['cap_on_after']
    near = []
    mixed = full = first_bat_pos = first_bat_gt20 = first_load_nz = first_load_160 = None
    for t, cid, d in rows:
        if cap_before - timedelta(seconds=3) <= t <= cap_after + timedelta(seconds=20):
            item = {
                'time_utc': base.fmt_utc(t),
                'time_local': base.fmt_local(t),
                'battery1_power_w': d.get('battery1_power'),
                'inverter_active_power_total_w': d.get('inverter_active_power_total'),
                'inverter_active_power_l1_w': d.get('inverter_active_power_l1'),
                'inverter_active_power_l2_w': d.get('inverter_active_power_l2'),
                'inverter_active_power_l3_w': d.get('inverter_active_power_l3'),
                'load_active_power_total_w': d.get('load_active_power_total'),
                'load_active_power_l1_w': d.get('load_active_power_l1'),
                'load_active_power_l2_w': d.get('load_active_power_l2'),
                'load_active_power_l3_w': d.get('load_active_power_l3'),
                'pcc_current_l1_a': d.get('pcc_current_l1'),
                'pcc_current_l2_a': d.get('pcc_current_l2'),
                'pcc_current_l3_a': d.get('pcc_current_l3'),
            }
            by_name = raw_by_cycle.get(cid, {})
            for metric in ('battery1_power', 'load_active_power_l1', 'load_active_power_l2',
                           'load_active_power_l3', 'load_active_power_total',
                           'inverter_active_power_l1', 'inverter_active_power_l2',
                           'inverter_active_power_l3'):
                words = (by_name.get(metric) or {}).get('raw_words')
                if words:
                    item[f'{metric}_raw'] = words[0]
            near.append(item)
        if t >= cap_before:
            l1 = d.get('inverter_active_power_l1')
            l2 = d.get('inverter_active_power_l2')
            l3 = d.get('inverter_active_power_l3')
            if mixed is None and l1 is not None and l2 is not None and l3 is not None:
                if l1 > 0 and l2 < 0:
                    mixed = t
            if full is None and l1 is not None and l2 is not None and l3 is not None:
                if l1 > 0 and l2 < 0 and l3 < 0:
                    full = t
            bat = d.get('battery1_power')
            if first_bat_pos is None and bat is not None and bat > 0:
                first_bat_pos = t
            if first_bat_gt20 is None and bat is not None and bat > 20:
                first_bat_gt20 = t
            load = d.get('load_active_power_total')
            if first_load_nz is None and load is not None and load > 0:
                first_load_nz = t
            if first_load_160 is None and load is not None and load >= 160:
                first_load_160 = t
    def fmt(t):
        return None if t is None else {'time_utc': base.fmt_utc(t), 'time_local': base.fmt_local(t)}
    return {
        'detection_interval_utc': [base.fmt_utc(cap_before), base.fmt_utc(cap_after)],
        'mixed_inverter_phase_sign_onset': fmt(mixed),
        'full_l1pos_l2neg_l3neg_onset': fmt(full),
        'battery_first_positive': fmt(first_bat_pos),
        'battery_first_above_20w': fmt(first_bat_gt20),
        'load_first_nonzero': fmt(first_load_nz),
        'load_first_ge_160w': fmt(first_load_160),
        'cycles': near,
    }


def load_ari_snapshot(dir_path: Path):
    """Load ARI decoded CSV (gz or plain) and auxiliary mode snapshots."""
    candidates = [dir_path / 'ari_decoded.csv.gz', dir_path / 'ari_decoded.csv']
    decoded_path = next((p for p in candidates if p.exists()), None)
    aux_candidates = [dir_path / 'ari_auxiliary.jsonl.gz', dir_path / 'ari_auxiliary.jsonl']
    aux_path = next((p for p in aux_candidates if p.exists()), None)
    cycles = collections.defaultdict(dict)
    times = {}
    if decoded_path:
        opener = gzip.open if str(decoded_path).endswith('.gz') else open
        with opener(decoded_path, 'rt', encoding='utf-8', newline='') as handle:
            for row in csv.DictReader(handle):
                value = row.get('value')
                if value in (None, ''):
                    continue
                try:
                    number = float(value)
                except ValueError:
                    continue
                if not math.isfinite(number):
                    continue
                cid = row['cycle_id']
                cycles[cid][row['name']] = number
                ts = row.get('response_timestamp') or row.get('cycle_started_at')
                if ts and (cid not in times or ts > times[cid]):
                    times[cid] = ts
    mode_rows = []
    mode_values = collections.Counter()
    if aux_path:
        for row in read_jsonl(aux_path):
            if row.get('parameter_id') != 'energy_storage_mode':
                continue
            outcome = row.get('communication_outcome', row.get('outcome'))
            if outcome not in (None, 'success'):
                continue
            val = row.get('value', row.get('value_json'))
            if isinstance(val, dict):
                val = val.get('fields', {}).get('energy_storage_mode', {}).get('value', val)
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except ValueError:
                    pass
            if isinstance(val, dict):
                val = val.get('value')
            raw = row.get('raw_words', row.get('raw_words_json'))
            try:
                mode = int(val)
            except (TypeError, ValueError):
                if raw:
                    mode = int(raw[0])
                else:
                    continue
            ts = (row.get('response_received_at') or row.get('snapshot_completed_at')
                  or row.get('completed_at'))
            if not ts:
                continue
            mode_rows.append((base.parse_ts(ts), mode))
            mode_values[mode] += 1
    mode_rows.sort()
    for cid, ts in list(times.items()):
        times[cid] = base.parse_ts(ts)
    return {
        'directory': dir_path.name,
        'cycles': cycles,
        'times': times,
        'mode_rows': mode_rows,
        'mode_counts': dict(mode_values),
    }


def _ari_mean(rows, name):
    vals = [d[name] for _, _, d in rows if d.get(name) is not None]
    return statistics.fmean(vals) if vals else None


def summarize_ari_window(cycles, times, start, end):
    rows = sorted(((times[cid], cid, d) for cid, d in cycles.items()
                   if cid in times and start <= times[cid] <= end), key=lambda x: x[0])
    out = {
        'start_utc': base.fmt_utc(start), 'end_utc': base.fmt_utc(end),
        'start_local': base.fmt_local(start), 'end_local': base.fmt_local(end),
        'duration_s': (end - start).total_seconds(), 'n': len(rows), 'metrics': {},
    }
    metrics = list(METRIC_NAMES) + [
        'inverter_active_power_l1', 'inverter_active_power_l2', 'inverter_active_power_l3',
        'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
    ]
    for name in dict.fromkeys(metrics):
        vals = [d[name] for _, _, d in rows if name in d and d[name] is not None]
        if vals:
            st = base.stat(vals)
            st['negative_count'] = sum(1 for v in vals if v < 0)
            st['positive_count'] = sum(1 for v in vals if v > 0)
            out['metrics'][name] = st
    derived = collections.defaultdict(list)
    for _, _, d in rows:
        if all(n in d for n in ('pv1_power', 'pv2_power')):
            derived['pv_total_power'].append(d['pv1_power'] + d['pv2_power'])
        if all(n in d for n in ('battery1_power', 'inverter_active_power_total')):
            pv = d.get('pv1_power', 0.0) + d.get('pv2_power', 0.0)
            derived['residual_dc_power'].append(
                d['battery1_power'] + d['inverter_active_power_total'] - pv)
            if all(n in d for n in ('battery1_voltage', 'battery1_current')):
                derived['residual_dc_power_vi'].append(
                    d['battery1_voltage'] * d['battery1_current']
                    + d['inverter_active_power_total'] - pv)
        if all(n in d for n in ('inverter_active_power_l1', 'inverter_active_power_l2',
                                'inverter_active_power_l3')):
            phases = [d[f'inverter_active_power_l{i}'] for i in (1, 2, 3)]
            derived['inverter_phase_sum'].append(sum(phases))
            derived['inverter_phase_abs_sum'].append(sum(abs(x) for x in phases))
            derived['inverter_phase_spread'].append(max(phases) - min(phases))
        if all(n in d for n in ('inverter_active_power_total', 'inverter_active_power_l1',
                                'inverter_active_power_l2', 'inverter_active_power_l3')):
            derived['inverter_total_minus_phase_sum'].append(
                d['inverter_active_power_total']
                - sum(d[f'inverter_active_power_l{i}'] for i in (1, 2, 3)))
        if all(n in d for n in ('pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3')):
            derived['pcc_current_mean'].append(
                sum(d[f'pcc_current_l{i}'] for i in (1, 2, 3)) / 3.0)
        if all(n in d for n in ('pcc_active_power_total', 'inverter_active_power_total',
                                'active_power_load_system_reported')):
            derived['pcc_minus_inv_minus_sysload'].append(
                d['pcc_active_power_total']
                - (d['inverter_active_power_total']
                   - d['active_power_load_system_reported']))
    for k, vals in derived.items():
        if vals:
            st = base.stat(vals)
            st['negative_count'] = sum(1 for v in vals if v < 0)
            st['positive_count'] = sum(1 for v in vals if v > 0)
            out['metrics'][k] = st
    return out


def scan_ari_windows(snapshot, guard_s=5.0, granularity_s=90.0, min_duration_s=60.0):
    """Find guarded zero-PV Self-use/Passive intervals inside verified mode runs.

    Mode observations are sparse (a few to tens of seconds apart). Same-mode
    observations separated by <= granularity_s are grouped. Inside each
    grouped run, cycles are split at any nonzero-PV sample; each zero-PV
    segment additionally receives guard_s edges. No PV or mode value is
    interpolated across a different-mode or nonzero-PV sample.
    """
    mode_rows = snapshot['mode_rows']
    runs = []
    for t, mode in mode_rows:
        if not runs or runs[-1][2] != mode or (t - runs[-1][1]).total_seconds() > granularity_s:
            runs.append([t, t, mode, 1, 0.0])
        else:
            gap = (t - runs[-1][1]).total_seconds()
            runs[-1][1] = t
            runs[-1][3] += 1
            runs[-1][4] = max(runs[-1][4], gap)
    windows = []
    rejected = []
    for start, end, mode, count, max_gap in runs:
        if mode not in (0, 3) or (end - start).total_seconds() < min_duration_s:
            continue
        guard = timedelta(seconds=guard_s)
        a = start + guard
        b = end - guard
        if b <= a:
            continue
        rows = sorted(((snapshot['times'][cid], cid, d) for cid, d in snapshot['cycles'].items()
                       if cid in snapshot['times'] and a <= snapshot['times'][cid] <= b),
                      key=lambda x: x[0])
        if not rows:
            continue
        segments = []
        cur = []
        for row in rows:
            pv = row[2].get('pv1_power', 0.0) + row[2].get('pv2_power', 0.0)
            if pv > 0.1:
                if cur:
                    segments.append(cur); cur = []
                continue
            cur.append(row)
        if cur:
            segments.append(cur)
        if not segments:
            rejected.append({
                'mode': mode, 'start_utc': base.fmt_utc(start), 'end_utc': base.fmt_utc(end),
                'n_cycles': len(rows), 'reason': 'no_zero_pv_segment',
            })
            continue
        for seg in segments:
            seg_start = seg[0][0] + guard
            seg_end = seg[-1][0] - guard
            if (seg_end - seg_start).total_seconds() < min_duration_s:
                continue
            summary = summarize_ari_window(snapshot['cycles'], snapshot['times'], seg_start, seg_end)
            summary.update({
                'id': f"mode{mode}_{base.fmt_utc(seg_start).replace(':', '').replace('-', '')}",
                'mode': mode,
                'mode_name': 'Self-use' if mode == 0 else 'Passive',
                'mode_observation_count': count,
                'mode_observation_span_utc': [base.fmt_utc(start), base.fmt_utc(end)],
                'max_mode_observation_gap_s': max_gap,
                'guard_s': guard_s,
                'pv_max_w': max(d.get('pv1_power', 0.0) + d.get('pv2_power', 0.0) for _, _, d in seg),
            })
            windows.append(summary)
    return {
        'directory': snapshot['directory'],
        'mode_counts': snapshot['mode_counts'],
        'windows': windows,
        'rejected_mode_runs': rejected,
    }

def headroom_analysis(condition_stats, ceilings_w=(0, 50, 100, 200, 400, 1000, 2000, 4000, 16000, 40000)):
    out = {}
    for pk in ('baseline_pre5', 'phase_a', 'phase_b', 'phase_c'):
        st = condition_stats.get(pk)
        if not st:
            continue
        mean_phases = [st[f'inverter_active_power_l{i}']['mean'] for i in (1, 2, 3)]
        p1_sum = sum(mean_phases)
        max_abs = max(abs(x) for x in mean_phases)
        spread = max(mean_phases) - min(mean_phases)
        floor_phases = [x if abs(x) >= 10.0 else (10.0 if x > 0 else -10.0)
                        for x in mean_phases]
        floor_max_abs = max(abs(x) for x in floor_phases)
        floor_spread = max(floor_phases) - min(floor_phases)
        rows = []
        for ceil in ceilings_w:
            h120 = max((ceil - p1_sum) / 3.0, 10.0)
            h112 = max((ceil - abs(p1_sum)) / 3.0, 10.0)
            rows.append({
                'ceiling_w': ceil,
                'h120_signed_filtered_steady_w': h120,
                'h112_abs_raw_w': h112,
                'h120_minus_h112_w': h120 - h112,
                'h120_max_abs_binds': floor_max_abs > h120,
                'h120_spread_binds': floor_spread > h120,
                'h112_max_abs_binds': floor_max_abs > h112,
                'h112_spread_binds': floor_spread > h112,
            })
        out[pk] = {
            'measured_p1_phase_mean_w': mean_phases,
            'measured_p1_sum_w': p1_sum,
            'measured_p1_abs_sum_w': abs(p1_sum),
            'measured_p1_phase_abs_sum_w': sum(abs(x) for x in mean_phases),
            'measured_phase_spread_w': spread,
            'floored_residual_max_abs_w': floor_max_abs,
            'floored_residual_spread_w': floor_spread,
            'headroom_threshold_nonbinding_l_v120_w': max(0.0, 3.0 * max(floor_max_abs, floor_spread) + p1_sum),
            'headroom_threshold_nonbinding_l_v112_w': max(0.0, 3.0 * max(floor_max_abs, floor_spread) + abs(p1_sum)),
            'conditional_ceilings': rows,
        }
    return out


def svg_panel(title, ylabel, series_specs, start, end, ymin, ymax,
              width=1200, height=300, left=72, right=20, top=38, bottom=46,
              tick_seconds=30, footer='UTC time; Vienna local = UTC+1 (CET).',
              out_path: Path | None = None):
    plot_w = width - left - right
    plot_h = height - top - bottom
    def x(t):
        return left + (t - start).total_seconds() / max(1.0, (end - start).total_seconds()) * plot_w
    def y(v):
        return top + (ymax - v) / max(1e-9, ymax - ymin) * plot_h
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
         f'<rect x="0" y="0" width="{width}" height="{height}" fill="white"/>']
    for i in range(5):
        val = ymin + (ymax - ymin) * i / 4
        yy = y(val)
        p.append(f'<line x1="{left}" y1="{yy:.2f}" x2="{left+plot_w}" y2="{yy:.2f}" stroke="#dddddd" stroke-width="0.8"/>')
        p.append(f'<text x="{left-8}" y="{yy+4:.2f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#333">{val:.0f}</text>')
    tick = start.replace(microsecond=0)
    while tick <= end:
        xx = x(tick)
        p.append(f'<line x1="{xx:.2f}" y1="{top}" x2="{xx:.2f}" y2="{top+plot_h}" stroke="#e8e8e8" stroke-width="0.7"/>')
        label = tick.astimezone(UTC).strftime('%H:%M:%S' if tick_seconds < 60 else '%H:%M')
        p.append(f'<text x="{xx:.2f}" y="{height-18}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#333">{label}</text>')
        tick += timedelta(seconds=tick_seconds)
    p.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#555" stroke-width="1"/>')
    p.append(f'<text x="{left}" y="21" font-family="sans-serif" font-size="14" font-weight="bold" fill="#111">{base.svg_escape(title)}</text>')
    p.append(f'<text x="15" y="{top+plot_h/2:.0f}" transform="rotate(-90 15 {top+plot_h/2:.0f})" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#333">{base.svg_escape(ylabel)}</text>')
    p.append(f'<text x="{left+plot_w-4}" y="{height-4}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#555">{base.svg_escape(footer)}</text>')
    for spec in series_specs:
        pts = spec['points']
        cur = []
        segs = []
        for t, v in pts:
            if v is None or not math.isfinite(v) or t < start - timedelta(seconds=1) or t > end + timedelta(seconds=1):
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
            d = ' '.join((('M' if i == 0 else 'L') + f'{x(t):.2f},{y(v):.2f}')
                         for i, (t, v) in enumerate(seg))
            p.append(f'<path d="{d}" fill="none" stroke="{spec["color"]}" stroke-width="{spec.get("width", 1.2)}" opacity="0.92"/>')
    lx, ly = left + 5, top + 13
    for spec in series_specs:
        label = spec['label']; color = spec['color']
        p.append(f'<line x1="{lx}" y1="{ly}" x2="{lx+18}" y2="{ly}" stroke="{color}" stroke-width="2"/>')
        p.append(f'<text x="{lx+22}" y="{ly+3}" font-family="sans-serif" font-size="10" fill="#222">{base.svg_escape(label)}</text>')
        lx += 22 + max(85, len(label) * 5.6)
        if lx > left + plot_w - 120:
            lx = left + 5; ly += 14
    p.append('</svg>')
    text = '\n'.join(p) + '\n'
    if out_path is not None:
        out_path.write_text(text)
    return text


def svg_bar_chart(title, categories, values, ymin, ymax, out_path: Path, width=1200, height=320):
    left, right, top, bottom = 75, 20, 42, 70
    plot_w = width - left - right
    plot_h = height - top - bottom
    def y(v):
        return top + (ymax - v) / max(1e-9, ymax - ymin) * plot_h
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
         f'<rect x="0" y="0" width="{width}" height="{height}" fill="white"/>',
         f'<text x="{left}" y="22" font-family="sans-serif" font-size="14" font-weight="bold" fill="#111">{base.svg_escape(title)}</text>']
    for i in range(5):
        val = ymin + (ymax - ymin) * i / 4
        yy = y(val)
        p.append(f'<line x1="{left}" y1="{yy:.2f}" x2="{left+plot_w}" y2="{yy:.2f}" stroke="#dddddd" stroke-width="0.8"/>')
        p.append(f'<text x="{left-8}" y="{yy+4:.2f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#333">{val:.0f}</text>')
    zero_y = y(0)
    p.append(f'<line x1="{left}" y1="{zero_y:.2f}" x2="{left+plot_w}" y2="{zero_y:.2f}" stroke="#555" stroke-width="1"/>')
    group_w = plot_w / max(1, len(categories))
    palette = ['#1f77b4', '#d62728', '#2ca02c', '#9467bd', '#ff7f0e']
    all_vals = [v for row in values for v in row]
    vmin = min(all_vals); vmax = max(all_vals)
    for ci, cat in enumerate(categories):
        cx = left + group_w * (ci + 0.5)
        p.append(f'<text x="{cx:.2f}" y="{height-32}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#222">{base.svg_escape(cat)}</text>')
        n = len(values[ci])
        bw = min(26, group_w / max(1, n + 2))
        x0 = cx - bw * n / 2
        for mi, val in enumerate(values[ci]):
            x1 = x0 + mi * bw
            if val >= 0:
                y1, y2 = y(val), zero_y
            else:
                y1, y2 = zero_y, y(val)
            p.append(f'<rect x="{x1:.2f}" y="{y1:.2f}" width="{bw-2:.2f}" height="{max(1.0, y2-y1):.2f}" fill="{palette[mi % len(palette)]}"/>')
    # legend using first row series labels supplied via global? derive from title context only
    p.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#555" stroke-width="1"/>')
    p.append('</svg>')
    out_path.write_text('\n'.join(p) + '\n')


def make_plots(rows, phases, events, plot_series, ari_windows, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = events['_raw_times']
    start = base.parse_ts(next(v['start_utc'] for k, v in phases.items() if k == 'baseline_pre5'))
    end = base.parse_ts(next(v['end_utc'] for k, v in phases.items() if k == 'phase_c'))
    def pts(name):
        return plot_series.get(name, [])
    svg_panel(
        'Labor Self-use 2026-12-22: inverter AC phase active powers (10 W registers; AC phase bits mask-unsupported)',
        'signed active power (W)',
        [
            {'label': 'Inverter L1', 'points': pts('inverter_active_power_l1'), 'color': '#1f77b4'},
            {'label': 'Inverter L2', 'points': pts('inverter_active_power_l2'), 'color': '#d62728'},
            {'label': 'Inverter L3', 'points': pts('inverter_active_power_l3'), 'color': '#2ca02c'},
        ], start, end, -100, 90, out_path=out_dir / '05_inverter_phase_active_power.svg',
    )
    svg_panel(
        'Labor Self-use 2026-12-22: reported LOAD/EPS total and phase registers (P2-derived; 10 W truncation)',
        'reported LOAD/EPS power (W)',
        [
            {'label': 'LOAD/EPS total', 'points': pts('load_active_power_total'), 'color': '#111111', 'width': 1.6},
            {'label': 'LOAD/EPS L1', 'points': pts('load_active_power_l1'), 'color': '#1f77b4'},
            {'label': 'LOAD/EPS L2', 'points': pts('load_active_power_l2'), 'color': '#d62728'},
            {'label': 'LOAD/EPS L3', 'points': pts('load_active_power_l3'), 'color': '#2ca02c'},
        ], start, end, -10, 210, out_path=out_dir / '06_load_eps_phase_reporting.svg',
    )
    zstart = raw['cap_on_before'] - timedelta(seconds=6)
    zend = raw['cap_on_after'] + timedelta(seconds=24)
    svg_panel(
        'Labor Self-use 2026-12-22: capacitor-reconnect transition (per-phase inverter P, battery, LOAD/EPS)',
        'reported power (W)',
        [
            {'label': 'Battery P (+ charge)', 'points': pts('battery1_power'), 'color': '#1f77b4'},
            {'label': 'Inverter total', 'points': pts('inverter_active_power_total'), 'color': '#000000'},
            {'label': 'Inverter L1', 'points': pts('inverter_active_power_l1'), 'color': '#6baed6'},
            {'label': 'Inverter L2', 'points': pts('inverter_active_power_l2'), 'color': '#fb6a4a'},
            {'label': 'Inverter L3', 'points': pts('inverter_active_power_l3'), 'color': '#74c476'},
            {'label': 'LOAD/EPS total', 'points': pts('load_active_power_total'), 'color': '#9467bd'},
        ], zstart, zend, -120, 220, tick_seconds=2,
        out_path=out_dir / '07_phase_c_reconnect_transition.svg',
        footer='UTC time (2 s grid); Vienna local = UTC+1 (CET). Sequential Modbus block offsets <=0.8 s.',
    )
    # Simple grouped comparison chart with deterministic legend footer.
    # Grouped comparison chart; only Self-use ARI windows are plotted.
    if ari_windows and rows is not None:
        def cond_mean(phase_key, metric):
            p = phases[phase_key]
            a = base.parse_ts(p['start_utc']); b = base.parse_ts(p['end_utc'])
            vals = [d[metric] for t, _, d in rows if a <= t <= b and d.get(metric) is not None]
            return statistics.fmean(vals) if vals else 0.0
        def ari_mean(item, metric):
            return item['metrics'].get(metric, {}).get('mean', 0.0)
        categories = []
        values = []
        for pk, label in [('baseline_pre5', 'Labor baseline'), ('phase_a', 'Labor A'),
                          ('phase_b', 'Labor B'), ('phase_c', 'Labor C')]:
            categories.append(label)
            values.append([
                cond_mean(pk, 'battery1_power'),
                cond_mean(pk, 'inverter_active_power_total'),
                cond_mean(pk, 'load_active_power_total'),
                cond_mean(pk, 'residual_dc_power'),
            ])
        for w in ari_windows:
            # Only Self-use windows belong in the comparison; Passive is shown in JSON.
            if w['mode'] != 0:
                continue
            label = 'ARI SU zero-PV ' + w['start_utc'][11:16]
            categories.append(label)
            values.append([
                ari_mean(w, 'battery1_power'),
                ari_mean(w, 'inverter_active_power_total'),
                ari_mean(w, 'load_active_power_total'),
                ari_mean(w, 'residual_dc_power'),
            ])
        title = 'Labor conditions vs ARI zero-PV Self-use: battery, inverter, LOAD/EPS, residual (W)'
        # Draw chart with manual 4-series legend on two text lines.
        left, right, top, bottom = 75, 20, 58, 86
        width, height = 1200, 340
        plot_w = width - left - right; plot_h = height - top - bottom
        ymin, ymax = -190, 210
        def y(v): return top + (ymax - v) / (ymax - ymin) * plot_h
        p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             f'<rect x="0" y="0" width="{width}" height="{height}" fill="white"/>',
             f'<text x="{left}" y="22" font-family="sans-serif" font-size="14" font-weight="bold" fill="#111">{base.svg_escape(title)}</text>']
        legend = [('Battery P (+ charge)', '#1f77b4'), ('Inverter AC total', '#d62728'),
                  ('LOAD/EPS total', '#2ca02c'), ('Residual P_bat+P_inv-P_pv', '#9467bd')]
        lx = left
        for label, color in legend:
            p.append(f'<rect x="{lx}" y="31" width="12" height="10" fill="{color}"/>')
            p.append(f'<text x="{lx+16}" y="40" font-family="sans-serif" font-size="10" fill="#222">{base.svg_escape(label)}</text>')
            lx += 205
        for i in range(5):
            val = ymin + (ymax - ymin) * i / 4; yy = y(val)
            p.append(f'<line x1="{left}" y1="{yy:.2f}" x2="{left+plot_w}" y2="{yy:.2f}" stroke="#dddddd" stroke-width="0.8"/>')
            p.append(f'<text x="{left-8}" y="{yy+4:.2f}" text-anchor="end" font-family="sans-serif" font-size="11" fill="#333">{val:.0f}</text>')
        zy = y(0)
        p.append(f'<line x1="{left}" y1="{zy:.2f}" x2="{left+plot_w}" y2="{zy:.2f}" stroke="#555" stroke-width="1"/>')
        gw = plot_w / max(1, len(categories))
        bw = 18
        for ci, cat in enumerate(categories):
            cx = left + gw * (ci + 0.5)
            x0 = cx - 2 * bw
            for mi, val in enumerate(values[ci]):
                x1 = x0 + mi * bw
                y1, y2 = (y(val), zy) if val >= 0 else (zy, y(val))
                p.append(f'<rect x="{x1:.2f}" y="{y1:.2f}" width="{bw-2:.2f}" height="{max(1.0, y2-y1):.2f}" fill="{legend[mi][1]}"/>')
            p.append(f'<text x="{cx:.2f}" y="{height-34}" text-anchor="middle" font-family="sans-serif" font-size="9" fill="#222">{base.svg_escape(cat)}</text>')
        p.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#555" stroke-width="1"/>')
        p.append(f'<text x="{left+plot_w-4}" y="{height-5}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#555">Reported registers only; ARI Passive windows excluded; not an independent energy balance.</text>')
        p.append('</svg>')
        (out_dir / '08_labor_vs_ari_zero_pv_selfuse.svg').write_text('\n'.join(p) + '\n')


def build_summary(ev_dir: Path, ari_dir: Path | None, extra_ari_dirs):
    cycles, by_cycle, series, rows, blocks, block_rows = base.load_evidence(ev_dir)
    raw_by_cycle = load_labor_raw(ev_dir)
    events = base.detect_events(by_cycle, blocks, rows)
    all_times = [t for t, _, _ in rows]
    phases, window_meta = base.define_phases(events, all_times)
    capability = load_capability_masks(blocks)
    load_eps = load_eps_raw_audit(blocks, rows)
    condition = {}
    for pk in ('baseline_pre5', 'baseline_full', 'phase_a', 'phase_b', 'phase_c',
               'post_bulb_caps_off'):
        if pk in phases:
            p = phases[pk]
            condition[pk] = condition_stats(rows, raw_by_cycle,
                                            base.parse_ts(p['start_utc']),
                                            base.parse_ts(p['end_utc']))
    transition = transition_detail(rows, raw_by_cycle, events)
    headroom = headroom_analysis(condition)
    p1_summary = {}
    for pk in ('baseline_pre5', 'phase_a', 'phase_b', 'phase_c'):
        st = condition[pk]
        p1_summary[pk] = {
            k: st.get(k, {}).get('mean') for k in (
                'inverter_phase_sum', 'inverter_phase_abs_sum',
                'inverter_phase_spread', 'inverter_total_minus_phase_sum',
                'load_phase_sum', 'load_total_minus_phase_sum',
                'pcc_current_mean', 'residual_dc_power', 'residual_dc_power_vi')
        }
    p1_summary['phase_b_load_eps_interval'] = {
        'observed_phase_raw_words': {'l1': 3, 'l2': 3, 'l3': 3, 'total': 9},
        'implied_p2_interval_per_phase_w_if_truncation': '[30,40)',
        'effective_reported_total_w': 90,
        'nominal_bulb_total_w': 120,
        'note': ('3x raw 3 means each P2-derived phase average lies in [30,40) W; '
                 'the ARM total is the sum of the already truncated phase words (90 W). '
                 'The independent inverter/battery step (~120 W) is consistent with '
                 'three true phase values near the top of that interval; the exact '
                 'per-phase hidden P2 values are not observable.'),
    }
    p1_summary['phase_c_load_eps_interval'] = {
        'observed_phase_raw_words': load_eps['raw_word_histograms'],
        'note': ('Reported LOAD/EPS phases are unsigned/clamped, 500-sample-averaged '
                 'P2-derived reporting words: V112 P2_i is per-phase abs(window sum) '
                 'before averaging/building. They are not a direct resistive load or '
                 'signed phase power measurement.'),
    }
    ari_scan = None
    ari_windows = []
    extra_scans = []
    if ari_dir:
        snapshot = load_ari_snapshot(ari_dir)
        ari_scan = scan_ari_windows(snapshot)
        ari_windows = ari_scan['windows']
    for extra in extra_ari_dirs:
        snapshot = load_ari_snapshot(extra)
        scan = scan_ari_windows(snapshot)
        extra_scans.append({
            'directory': scan['directory'],
            'mode_counts': scan['mode_counts'],
            'zero_pv_windows': [
                {'id': w['id'], 'mode': w['mode'], 'mode_name': w['mode_name'],
                 'start_utc': w['start_utc'], 'end_utc': w['end_utc'],
                 'n_cycles': w['n'], 'metrics': {
                     k: w['metrics'].get(k, {}).get('mean')
                     for k in ('battery1_power', 'inverter_active_power_total',
                               'load_active_power_total', 'residual_dc_power')
                 }}
                for w in scan['windows']
            ],
            'rejected_mode_runs': scan['rejected_mode_runs'],
        })
    comparison = {}
    if ari_windows and 'phase_c' in condition:
        lc = condition['phase_c']
        for w in ari_windows:
            if w['mode'] != 0:
                continue
            def mean_metric(m):
                return w['metrics'].get(m, {}).get('mean')
            comparison[w['id']] = {
                'ari_start_utc': w['start_utc'], 'ari_end_utc': w['end_utc'],
                'ari_n': w['n'],
                'ari_battery_w': mean_metric('battery1_power'),
                'labor_phase_c_battery_w': lc['battery1_power']['mean'],
                'ari_inverter_total_w': mean_metric('inverter_active_power_total'),
                'labor_phase_c_inverter_total_w': lc['inverter_active_power_total']['mean'],
                'ari_load_total_w': mean_metric('load_active_power_total'),
                'labor_phase_c_load_total_w': lc['load_active_power_total']['mean'],
                'ari_system_load_w': mean_metric('active_power_load_system_reported'),
                'labor_phase_c_system_load_w': lc['active_power_load_system_reported']['mean'],
                'ari_pcc_current_mean_a': mean_metric('pcc_current_mean'),
                'labor_phase_c_pcc_current_mean_a': lc['pcc_current_mean']['mean'],
                'ari_residual_p_w': mean_metric('residual_dc_power'),
                'labor_phase_c_residual_p_w': lc['residual_dc_power']['mean'],
                'ari_inverter_phases_w': [mean_metric(f'inverter_active_power_l{i}') for i in (1, 2, 3)],
                'labor_phase_c_inverter_phases_w': [lc[f'inverter_active_power_l{i}']['mean'] for i in (1, 2, 3)],
                'ari_battery_minus_labor_c_w': (mean_metric('battery1_power') or 0) - lc['battery1_power']['mean'],
                'ari_inverter_minus_labor_c_w': (mean_metric('inverter_active_power_total') or 0) - lc['inverter_active_power_total']['mean'],
                'note': ('Matched zero-PV Self-use connected-capacitor comparison; ARI V120005 vs '
                         'Labor V112351. Similar PCC currents and LOAD/EPS reporting coexist '
                         'with opposite battery/inverter signs.'),
            }
    provenance = {
        'measurement_chain': {
            'P1_i': 'CLA task 5 signed product V1_i*I1_i, window-averaged; maps to inverter telemetry 0x0485/0x048F/0x049A/0x04A5',
            'P2_i': 'Separate CLA task 5 product set V2_i*I2_i from distinct ADC/calibration group; V120 signed, V112 abs(window sum) per phase; not CHINT and not proven to be LOAD/EPS/grid net',
            'corrected_phases': 'V120: P1_i - P2_i + CAN31_i - CAN33_i in main path; V112: P1_i - |P2_i| in main path (CAN correction enters downstream only per prior static trace)',
            'slot_box': 'Both builds call shared multi-slot accumulator 0x90663 (V120) / 0x8FEFA (V112) with internal main-path values and meter-parser values; p17 phase sums add slot sums and clamped K bias; runtime slot occupancy/order unproven',
            'headroom': 'V120 0x89952 uses filtered signed sum(P1) with L=min(p1b@0e,p1c@10); V112 0x8AAC5 uses raw |sum(P1)| with L=min(p1b@0c,p1c@12); H=max((L-term)/3,10); neither uses sum(|P1_i|)',
            'load_eps_reporting': 'V120 builder 0x88174/882FC uses 500-sample-averaged P2 phases + correction, max(0), f32toi16(0.1*); V112 builder 0x87804/later uses p3B7 500-sample-averaged per-phase |P2| x max(p35F@1c,1), f32toi32; ARM parser divides by 10 and sums truncated phase words for 0x0504',
            'selfuse_mode0': 'ARM V120 0x1574 / V112 0x159C writes Gdes=0 and symmetric +/-Pmax schedule; dispatcher sends same B2/00 frame as Passive; V120 has conditional feedback-reduced negative bound, V112 symmetric',
            'ds_shared': 'No separate Self-use DS law: V120 DS 0x87BA5 / V112 DS 0x88507 run under schedule bounds; Passive mode3 handler is bypassed, DS law is shared',
        },
        'load_eps_control_participation': {
            'classification': 'reporting/display telemetry only in reviewed ARM/DS control paths',
            'evidence': ('LOAD/EPS struct 0x04001768 (V120)/0x04002e70 (V112) response builder and display formatting paths; '
                         'mode-0 Self-use handler reads 0x0485/0x0488/0x04AE totals, not LOAD/EPS phase/total fields; '
                         'DS mode-0 feedback sources are p17/p3B7 fields, not ARM LOAD/EPS registers.'),
        },
        'viewer_feasibility': {
            'can_read_display': True,
            'can_reproduce_labor_selfuse_phase_c_at_ari_via_supported_commands': False,
            'supported_commands': ['operating mode 0/3/4 (restricted)', 'Passive schedule 0x1187/6 (restricted, mode 3)', 'remote power block 0x1105/5 (restricted)', 'feed-in limitation 0x1023/2 (restricted; not physically commissioned)', 'remote on/off 0x1104/1 (restricted)'],
            'non_supported_or_physically_untested': ['Unbalanced Support 0x1038 write rejected once with exception 0x04 and not physically commissioned', 'no signed per-phase active-power setpoint', 'no capacitor/load/electrical switching', 'no firmware V112/V120 change', 'extended Passive 10-word semantics not physically verified/offered'],
            'reason': ('Labor Phase C requires a connected-capacitor physical state plus V112 Self-use behavior. '
                       'The Viewer cannot switch capacitors/loads; Self-use mode 0 does not expose user schedule writes; '
                       'Passive mode 3 changes the operating mode semantics and uses a user schedule rather than Self-use +/-Pmax; '
                       'V120/V112 firmware differs in P2 sign, headroom and DS law.'),
        },
    }
    plt_series = base.make_series_for_plot(rows)
    return {
        'contract': 'selfuse_phase_asymmetry_analysis_v1',
        'source_evidence_dir': ev_dir.name,
        'analysis_window': window_meta,
        'capability_masks': capability,
        'condition_stats': condition,
        'p1_p2_phase_summary': p1_summary,
        'headroom_comparison': headroom,
        'transition_capacitor_reconnect': transition,
        'load_eps_raw_audit': load_eps,
        'ari_zero_pv_scan': ari_scan,
        'ari_extra_scans': extra_scans,
        'ari_labor_comparison': comparison,
        'provenance_and_feasibility': provenance,
        'events': {k: v for k, v in events.items() if not k.startswith('_') and k != 'points_for_plot'},
        'phases': {k: {kk: vv for kk, vv in v.items() if not kk.startswith('_')} for k, v in phases.items()},
        '_plot_series': plt_series,
        '_phases_internal': phases,
        '_events_internal': events,
        '_rows': rows,
    }


def write_csv(summary, out_dir: Path):
    # Sanitized flat per-condition metric summary plus phase-C reconnect cycles.
    with (out_dir / 'phase_control_summary.csv').open('w', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(['condition', 'metric', 'n', 'mean', 'median', 'min', 'max', 'std', 'sem', 'negative_count'])
        for pk, st in summary['condition_stats'].items():
            for metric, values in sorted(st.items()):
                if not isinstance(values, dict) or 'mean' not in values:
                    continue
                writer.writerow([pk, metric, values.get('n'), values.get('mean'),
                                 values.get('median'), values.get('min'), values.get('max'),
                                 values.get('std'), values.get('sem'), values.get('negative_count')])
    with (out_dir / 'phase_c_reconnect_cycles.csv').open('w', newline='') as handle:
        fields = ['time_utc', 'time_local', 'battery1_power_w', 'inverter_active_power_total_w',
                  'inverter_active_power_l1_w', 'inverter_active_power_l2_w',
                  'inverter_active_power_l3_w', 'load_active_power_total_w',
                  'load_active_power_l1_w', 'load_active_power_l2_w',
                  'load_active_power_l3_w', 'pcc_current_l1_a', 'pcc_current_l2_a',
                  'pcc_current_l3_a']
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in summary['transition_capacitor_reconnect']['cycles']:
            writer.writerow({k: row.get(k) for k in fields})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-dir', required=True,
                    help='Preserved 2026-12-22 Labor Self-use R/C bundle')
    ap.add_argument('--output-dir', required=True)
    ap.add_argument('--plots-dir', default=None)
    ap.add_argument('--ari-snapshot', default=None,
                    help='Optional preserved ARI snapshot directory with ari_decoded.csv(.gz) and ari_auxiliary.jsonl(.gz)')
    ap.add_argument('--extra-ari-snapshot', action='append', default=[],
                    help='Additional preserved ARI snapshot directory scanned for zero-PV mode windows')
    args = ap.parse_args()
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    plots_dir = Path(args.plots_dir) if args.plots_dir else out_dir / 'plots'
    summary = build_summary(Path(args.evidence_dir),
                            Path(args.ari_snapshot) if args.ari_snapshot else None,
                            [Path(p) for p in args.extra_ari_snapshot])
    plots_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    make_plots(summary['_rows'], summary['_phases_internal'], summary['_events_internal'],
               summary['_plot_series'],
               summary['ari_zero_pv_scan']['windows'] if summary['ari_zero_pv_scan'] else [],
               plots_dir)
    public = {k: v for k, v in summary.items() if not k.startswith('_')}
    (out_dir / 'selfuse_phase_asymmetry_summary.json').write_text(
        json.dumps(public, indent=2, sort_keys=True) + '\n')
    write_csv(public, out_dir)
    print(json.dumps({
        'evidence': ev_dir_name(Path(args.evidence_dir)),
        'conditions': {pk: {
            'inverter_phase_means_w': [public['condition_stats'][pk][f'inverter_active_power_l{i}']['mean'] for i in (1, 2, 3)],
            'battery_w': public['condition_stats'][pk]['battery1_power']['mean'],
            'load_total_w': public['condition_stats'][pk]['load_active_power_total']['mean'],
        } for pk in ('baseline_pre5', 'phase_a', 'phase_b', 'phase_c')},
        'capacitor_reconnect_onsets': {
            k: v for k, v in public['transition_capacitor_reconnect'].items()
            if k.endswith('onset') or k in ('battery_first_positive', 'battery_first_above_20w',
                                            'load_first_nonzero', 'load_first_ge_160w')
        },
        'ari_windows': [
            {'id': w['id'], 'mode': w['mode'], 'start_utc': w['start_utc'],
             'end_utc': w['end_utc'], 'n': w['n']}
            for w in (public['ari_zero_pv_scan']['windows'] if public['ari_zero_pv_scan'] else [])
        ],
        'output': str(out_dir),
    }, indent=2))


def ev_dir_name(path: Path):
    return path.name


if __name__ == '__main__':
    main()
