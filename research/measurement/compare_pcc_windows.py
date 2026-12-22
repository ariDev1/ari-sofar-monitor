#!/usr/bin/env python3
"""Reconstruct preserved ARI B (2026-12-19 L12) and Labor C (2026-12-21 20:22:49-20:26:22)
raw measurement windows for the 94.77 W reported-PCC comparison.
Read-only over private preserved evidence; no production/network access.
"""
import argparse, csv, gzip, json, math, statistics, sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / '.private-evidence'
E19 = E21 = None

def ts(s):
    if s is None: return None
    return datetime.fromisoformat(s.replace('Z','+00:00'))

def load_decoded(path, device, start, end):
    rows = defaultdict(list)
    with gzip.open(path, 'rt', newline='') as f:
        r = csv.DictReader(f)
        for row in r:
            if row['device_id'] != device: continue
            t = ts(row.get('response_timestamp') or row.get('cycle_started_at'))
            if t is None or not (start <= t <= end): continue
            try: val = float(row['value'])
            except (ValueError, TypeError): continue
            rows[row['name']].append((t, val, row.get('original_register_words')))
    return rows

def load_measurements(path, device, start, end):
    rows = defaultdict(list)
    with gzip.open(path, 'rt') as f:
        for line in f:
            d = json.loads(line)
            if d['device_id'] != device: continue
            t = ts(d.get('response_received_at') or d.get('request_started_at'))
            if t is None or not (start <= t <= end): continue
            try: val = float(d['value'])
            except (ValueError, TypeError): continue
            rows[d['name']].append((t, val, d.get('raw_words_json')))
    return rows

def summarize(rows):
    out = {}
    for name, vals in sorted(rows.items()):
        xs = [x[1] for x in vals]
        if not xs: continue
        raw = sorted(set(x[2] for x in vals if x[2] is not None))[:12]
        out[name] = {
            'n': len(xs),
            'mean': statistics.fmean(xs),
            'std': statistics.pstdev(xs) if len(xs) > 1 else 0.0,
            'min': min(xs), 'max': max(xs),
            'raw_examples': raw,
        }
    return out

def parse_pair_ts(rows, names):
    # compute per-cycle derived quantities by timestamp proximity; use nearest within 1.2s
    # simpler: average per-name means and also match by timestamp
    pass

def main():
    global E19, E21
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default=str(DEFAULT_EVIDENCE_ROOT),
                    help='directory containing the preserved experiment-* evidence folders')
    ap.add_argument('--output-dir', default=None,
                    help='output directory (default: <evidence-root>/research-analysis-output)')
    args = ap.parse_args()
    root = Path(args.evidence_root)
    E19 = root / 'experiment-20261219T102453Z-production-snapshot'
    E21 = root / 'experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z'
    out_dir = Path(args.output_dir) if args.output_dir else root / 'research-analysis-output'
    out_dir.mkdir(parents=True, exist_ok=True)
    w_b = (ts('2026-12-19T10:14:02+00:00'), ts('2026-12-19T10:25:13+00:00'))
    w_s = (ts('2026-12-19T08:52:00+00:00'), ts('2026-12-19T09:00:00+00:00'))
    w_c = (ts('2026-12-21T20:22:49.5+00:00'), ts('2026-12-21T20:26:22+00:00'))
    res = {}
    res['ARI_L12_20261219'] = summarize(load_decoded(E19/'ari_decoded.csv.gz', 'inverter_home', *w_b))
    res['LABOR_simultaneous_20261219'] = summarize(load_decoded(E19/'labor_decoded.csv.gz', 'inverter_lab', *w_b))
    res['LABOR_C_20261221'] = summarize(load_measurements(E21/'measurements.jsonl.gz', 'inverter_lab', *w_c))
    res['ARI_S1_20261219'] = summarize(load_decoded(E19/'ari_decoded.csv.gz', 'inverter_home', *w_s))
    out = out_dir / 'pcc_window_summary.json'
    out.write_text(json.dumps(res, indent=2))
    for label in ['ARI_L12_20261219','LABOR_C_20261221','LABOR_simultaneous_20261219','ARI_S1_20261219']:
        print('\n==',label,'==')
        for k in ['battery1_power','battery1_voltage','battery1_current','battery1_soc','battery1_temperature',
                  'pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3',
                  'pcc_current_l1','pcc_current_l2','pcc_current_l3',
                  'ac_voltage_l1','ac_voltage_l2','ac_voltage_l3',
                  'inverter_active_power_total','inverter_active_power_l1','inverter_active_power_l2','inverter_active_power_l3',
                  'inverter_current_l1','inverter_current_l2','inverter_current_l3',
                  'load_active_power_total','load_active_power_l1','load_active_power_l2','load_active_power_l3',
                  'active_power_load_system_reported','active_power_external_generation_reported',
                  'pv1_power','pv2_power','dc_bus_voltage','ac_frequency',
                  'inverter_power_factor_l1_candidate','pcc_power_factor_l1']:
            if k in res[label]:
                v=res[label][k]
                print(f"{k:46s} n={v['n']:4d} mean={v['mean']:10.3f} sd={v['std']:8.3f} [{v['min']},{v['max']}] raw={v['raw_examples'][:3]}")

if __name__ == '__main__':
    main()
