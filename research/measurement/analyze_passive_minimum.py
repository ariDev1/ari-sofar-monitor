#!/usr/bin/env python3
"""Reconstruct preserved Passive 0/50/400 windows for the +10.82 W discrepancy.

Read-only over preserved private evidence. Does not access any device, service,
production database or network. Reports schedule readbacks, mode/timeout/BMS
state, battery/current/voltage statistics, quantisation histograms, gaps and
within-window trend/settledness checks.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / '.private-evidence'


def ts(s):
    if not s:
        return None
    return datetime.fromisoformat(str(s).replace('Z', '+00:00'))


def raw_words(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return value
    return value


def load_decoded_csv(path, device, start, end):
    """Return rows by cycle_id with response timestamps."""
    cycles = defaultdict(dict)
    times = {}
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt', newline='') as f:
        for row in csv.DictReader(f):
            if row.get('device_id') != device:
                continue
            t = ts(row.get('response_timestamp') or row.get('cycle_started_at'))
            if t is None or not (start <= t <= end):
                continue
            try:
                v = float(row['value'])
            except (TypeError, ValueError, KeyError):
                continue
            cid = row.get('cycle_id')
            cycles[cid][row['name']] = v
            times.setdefault(cid, t)
    return [(times[c], d) for c, d in cycles.items()]


def load_measurements_jsonl(path, device, start, end):
    cycles = defaultdict(dict)
    times = {}
    with gzip.open(path, 'rt') as f:
        for line in f:
            d = json.loads(line)
            if d.get('device_id') != device:
                continue
            t = ts(d.get('response_received_at') or d.get('request_started_at'))
            if t is None or not (start <= t <= end):
                continue
            try:
                v = float(d['value'])
            except (KeyError, TypeError, ValueError):
                continue
            cid = d.get('cycle_id')
            cycles[cid][d['name']] = v
            times.setdefault(cid, t)
    return [(times[c], d) for c, d in cycles.items()]


def load_aux_jsonl(path, start, end, snapshots=None):
    """Load auxiliary blocks into {parameter_id: [(time, raw_words, value)]}."""
    out = defaultdict(list)
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt') as f:
        for line in f:
            d = json.loads(line)
            t = ts(d.get('response_received_at') or d.get('request_started_at'))
            if t is None or not (start <= t <= end):
                continue
            if snapshots is not None:
                if snapshots.get(d.get('snapshot_id')) != d.get('device_id'):
                    # E21 snapshots carry device_id; blocks refer by snapshot_id.
                    pass
            pid = d.get('parameter_id')
            if not pid:
                continue
            rw = d.get('raw_words')
            if rw is None:
                rw = raw_words(d.get('raw_words_json'))
            val = d.get('value')
            if val is None and d.get('value_json') is not None:
                try:
                    val = json.loads(d['value_json']) if isinstance(d['value_json'], str) else d['value_json']
                except Exception:
                    val = d['value_json']
            out[pid].append((t, rw, val))
    for pid in out:
        out[pid].sort(key=lambda x: x[0])
    return out


def load_aux_e21(blocks_path, snapshots_path, device, start, end):
    snap_dev = {}
    with gzip.open(snapshots_path, 'rt') as f:
        for line in f:
            d = json.loads(line)
            snap_dev[d['snapshot_id']] = d.get('device_id')
    out = defaultdict(list)
    with gzip.open(blocks_path, 'rt') as f:
        for line in f:
            d = json.loads(line)
            if snap_dev.get(d.get('snapshot_id')) != device:
                continue
            t = ts(d.get('response_received_at'))
            if t is None or not (start <= t <= end):
                continue
            pid = d.get('parameter_id')
            if not pid:
                continue
            rw = d.get('raw_words')
            if rw is None:
                rw = raw_words(d.get('raw_words_json'))
            out[pid].append((t, rw, None))
    for pid in out:
        out[pid].sort(key=lambda x: x[0])
    return out


def stat(values):
    vals = [v for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    if not vals:
        return None
    return {
        'n': len(vals),
        'mean': statistics.fmean(vals),
        'median': statistics.median(vals),
        'std_sample': statistics.stdev(vals) if len(vals) > 1 else 0.0,
        'min': min(vals),
        'max': max(vals),
    }


def mean_in(rows, name, start, end):
    return stat([d.get(name) for t, d in rows if start <= t <= end and name in d])


def window_summary(rows, start, end, aux, command_records=None, schedule_expected=(0, 0, 0, 50, 0, 400)):
    cycles = sorted(rows, key=lambda x: x[0])
    times = [t for t, _ in cycles]
    diffs = [(times[i + 1] - times[i]).total_seconds() for i in range(len(times) - 1)]
    summary = {
        'window': {'start': start.isoformat(), 'end': end.isoformat(),
                   'duration_s': (end - start).total_seconds(),
                   'decoded_cycles': len(cycles), 'first_cycle': times[0].isoformat() if times else None,
                   'last_cycle': times[-1].isoformat() if times else None,
                   'median_cycle_s': statistics.median(diffs) if diffs else None,
                   'max_gap_s': max(diffs) if diffs else None,
                   'gaps_over_5s': sum(1 for x in diffs if x > 5.0)},
        'battery_power_w': stat([d.get('battery1_power') for _, d in cycles]),
        'battery_voltage_v': stat([d.get('battery1_voltage') for _, d in cycles]),
        'battery_current_a': stat([d.get('battery1_current') for _, d in cycles]),
        'battery_vi_w': stat([d.get('battery1_voltage', 0) * d.get('battery1_current', 0)
                              for _, d in cycles if 'battery1_voltage' in d and 'battery1_current' in d]),
        'battery_soc': stat([d.get('battery1_soc') for _, d in cycles]),
        'battery_temp': stat([d.get('battery1_temperature') for _, d in cycles]),
        'pcc_total_w': stat([d.get('pcc_active_power_total') for _, d in cycles]),
        'inverter_total_w': stat([d.get('inverter_active_power_total') for _, d in cycles]),
        'load_total_w': stat([d.get('load_active_power_total') for _, d in cycles]),
        'pv1_power_w': stat([d.get('pv1_power') for _, d in cycles]),
        'pv2_power_w': stat([d.get('pv2_power') for _, d in cycles]),
        'dc_bus_voltage_v': stat([d.get('dc_bus_voltage') for _, d in cycles]),
    }
    bp = [d.get('battery1_power') for _, d in cycles if 'battery1_power' in d]
    summary['battery_power_histogram_w'] = {str(k): v for k, v in sorted(Counter(bp).items())}
    summary['battery_current_histogram_a'] = {str(k): v for k, v in
                                               sorted(Counter(d.get('battery1_current') for _, d in cycles
                                                              if 'battery1_current' in d).items())}
    # Settledness: first/last 30/60 s, linear trend, missingness.
    for dur in (30, 60):
        summary[f'first_{dur}s_battery_w'] = mean_in(cycles, 'battery1_power', start, min(end, start.replace() + __import__('datetime').timedelta(seconds=dur))) if False else stat(
            [d.get('battery1_power') for t, d in cycles if (t - start).total_seconds() <= dur and 'battery1_power' in d])
        summary[f'last_{dur}s_battery_w'] = stat(
            [d.get('battery1_power') for t, d in cycles if (end - t).total_seconds() <= dur and 'battery1_power' in d])
    paired = [(t.timestamp(), d.get('battery1_power')) for t, d in cycles if 'battery1_power' in d]
    if len(paired) > 2:
        tx = [x for x, _ in paired]; ty = [y for _, y in paired]
        mx = statistics.fmean(tx); my = statistics.fmean(ty)
        den = sum((x - mx) ** 2 for x in tx)
        summary['battery_power_linear_slope_w_per_s'] = (
            sum((x - mx) * (y - my) for x, y in paired) / den if den else 0.0)
    summary['battery_samples_below_50w_fraction'] = (
        sum(1 for x in bp if x < 50.0) / len(bp) if bp else None)
    # Auxiliary state
    aux_summary = {}
    for pid in ('passive_setpoints', 'passive_scheduling_block', 'energy_storage_mode',
                'passive_timeout_group', 'passive_allowed_feed_in',
                'passive_allowed_grid_import', 'battery_current_limits',
                'bms_alarms', 'bms_protection', 'fault_words_1_18_0405',
                'fault_words_19_30', 'bms_realtime'):
        vals = aux.get(pid, [])
        if not vals:
            continue
        raws = [tuple(v[1]) if isinstance(v[1], (list, tuple)) else v[1] for v in vals]
        distinct = Counter(raws)
        aux_summary[pid] = {
            'n': len(vals),
            'first': vals[0][0].isoformat(),
            'last': vals[-1][0].isoformat(),
            'distinct_raw': [{'raw': list(k) if isinstance(k, tuple) else k,
                              'count': c} for k, c in distinct.most_common(12)],
        }
    summary['auxiliary_readbacks'] = aux_summary
    # Applied command audit rows if available.
    if command_records:
        summary['applied_commands'] = command_records
    return summary


def commands_e19(path, start, end):
    out = []
    p = Path(path)
    if not p.exists():
        return out
    opener = gzip.open if p.suffix == '.gz' else open
    with opener(p, 'rt') as f:
        for line in f:
            d = json.loads(line)
            t = ts(d.get('recorded_at'))
            if t is None or not (start <= t <= end):
                continue
            if d.get('command_type') not in ('prepare_combined_passive_target',
                                             'prepare_operating_mode_transition'):
                continue
            pl = json.loads(d.get('payload_json') or '{}')
            tr = json.loads(d.get('transmission_result_json') or '{}')
            out.append({
                'time': t.isoformat(),
                'command_type': d.get('command_type'),
                'register_hex': pl.get('register_hex'),
                'proposed_value': pl.get('proposed_value'),
                'raw_encoded_words': pl.get('raw_encoded_words'),
                'outcome': tr.get('outcome'),
                'applied': tr.get('applied'),
                'readback_match': tr.get('readback_match'),
                'readback_raw_words': tr.get('readback_raw_words'),
            })
    return out


def commands_e21(path, device, start, end):
    out = []
    with gzip.open(path, 'rt') as f:
        for line in f:
            d = json.loads(line)
            if d.get('device_id') != device:
                continue
            t = ts(d.get('recorded_at'))
            if t is None or not (start <= t <= end):
                continue
            if d.get('command_type') not in ('prepare_combined_passive_target',
                                             'prepare_operating_mode_transition'):
                continue
            pl = json.loads(d['payload_json'])
            tr = json.loads(d.get('transmission_result_json') or '{}')
            out.append({
                'time': t.isoformat(),
                'command_type': d.get('command_type'),
                'register_hex': pl.get('register_hex'),
                'proposed_value': pl.get('proposed_value'),
                'raw_encoded_words': pl.get('raw_encoded_words'),
                'outcome': tr.get('outcome'),
                'applied': tr.get('applied'),
                'readback_match': tr.get('readback_match'),
                'readback_raw_words': tr.get('readback_raw_words'),
            })
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default=str(DEFAULT_EVIDENCE_ROOT))
    ap.add_argument('--output-dir', default=None)
    a = ap.parse_args()
    er = Path(a.evidence_root)
    outdir = Path(a.output_dir) if a.output_dir else er / 'research-analysis-output'
    outdir.mkdir(parents=True, exist_ok=True)
    E1 = er / 'experiment-20261219T085229Z-090729Z'
    E19 = er / 'experiment-20261219T102453Z-production-snapshot'
    E21 = er / 'experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z'

    result = {}

    # ARI 08:52 S1 0/50/400 sustained window.
    s1_start = ts('2026-12-19T08:52:31.854436+00:00')
    s1_end = ts('2026-12-19T08:59:56.591163+00:00')
    aux1 = load_aux_jsonl(E1 / 'ari_auxiliary.jsonl', s1_start, s1_end)
    rows1 = load_decoded_csv(E1 / 'ari_decoded.csv', 'inverter_home', s1_start, s1_end)
    result['ARI_S1_20261219_0852'] = window_summary(
        rows1, s1_start, s1_end, aux1,
        commands_e19(E19 / 'physical_commands.jsonl.gz',
                     ts('2026-12-19T08:52:00+00:00'), ts('2026-12-19T08:59:56.591163+00:00')))

    # ARI L12 0/50/400 window after Blo=320 trigger.
    l12_start = ts('2026-12-19T10:14:01.705502+00:00')
    l12_end = ts('2026-12-19T10:25:13+00:00')
    aux19 = load_aux_jsonl(E19 / 'ari_auxiliary.jsonl.gz', l12_start, l12_end)
    rows19 = load_decoded_csv(E19 / 'ari_decoded.csv.gz', 'inverter_home', l12_start, l12_end)
    result['ARI_L12_20261219_1014'] = window_summary(
        rows19, l12_start, l12_end, aux19,
        commands_e19(E19 / 'physical_commands.jsonl.gz',
                     ts('2026-12-19T10:14:01+00:00'), ts('2026-12-19T10:25:13+00:00')))

    # Labor C 0/50/400 window.
    c_start = ts('2026-12-21T20:22:49.491080+00:00')
    c_end = ts('2026-12-21T20:26:22.035996+00:00')
    aux21 = load_aux_e21(E21 / 'auxiliary_blocks.jsonl.gz', E21 / 'auxiliary_snapshots.jsonl.gz',
                         'inverter_lab', c_start, c_end)
    rows21 = load_measurements_jsonl(E21 / 'measurements.jsonl.gz', 'inverter_lab', c_start, c_end)
    result['LABOR_C_20261221_2022'] = window_summary(
        rows21, c_start, c_end, aux21,
        commands_e21(E21 / 'physical_commands.jsonl.gz', 'inverter_lab',
                     ts('2026-12-21T20:22:00+00:00'), ts('2026-12-21T20:26:23+00:00')))

    # ARI S2 0/100/400 context window.
    s2_start = ts('2026-12-19T09:02:02.443859+00:00')
    s2_end = ts('2026-12-19T09:07:23.449453+00:00')
    aux_s2 = load_aux_jsonl(E1 / 'ari_auxiliary.jsonl', s2_start, s2_end)
    rows_s2 = load_decoded_csv(E1 / 'ari_decoded.csv', 'inverter_home', s2_start, s2_end)
    result['ARI_S2_20261219_0902'] = window_summary(rows_s2, s2_start, s2_end, aux_s2)

    (outdir / 'passive_minimum_premise.json').write_text(json.dumps(result, indent=2, default=str))
    for label, r in result.items():
        print(f"[{label}] duration={r['window']['duration_s']:.2f}s n={r['battery_power_w']['n']} "
              f"mean={r['battery_power_w']['mean']:.3f}W [{r['battery_power_w']['min']},{r['battery_power_w']['max']}] "
              f"I={r['battery_current_a']['mean']:.4f}A V={r['battery_voltage_v']['mean']:.3f}V "
              f"VxI={r['battery_vi_w']['mean']:.3f}W gaps>5s={r['window']['gaps_over_5s']} "
              f"first60={r['first_60s_battery_w']['mean']:.2f} last60={r['last_60s_battery_w']['mean']:.2f}")
        print('  hist:', r['battery_power_histogram_w'])
        print('  aux:', {k: (v['n'], v['distinct_raw'][:2]) for k, v in r['auxiliary_readbacks'].items()})


if __name__ == '__main__':
    main()
