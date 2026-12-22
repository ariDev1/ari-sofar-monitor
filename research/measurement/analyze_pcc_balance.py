#!/usr/bin/env python3
"""Cycle-aligned analysis of preserved ARI L12/S1 and Labor C windows.
Verifies reported-sign balance identities, phase apparent/reactive estimates,
quantization and 94.77 W PCC difference decomposition. Read-only over
preserved private evidence; outputs JSON/CSV under ../output.
"""
import argparse, csv, gzip, json, math, statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / '.private-evidence'
E19 = E21 = OUT = None

def ts(s): return datetime.fromisoformat(s.replace('Z','+00:00'))

def load_cycles_csv(path, device, start, end):
    cycles = defaultdict(dict)
    times = {}
    with gzip.open(path,'rt',newline='') as f:
        for row in csv.DictReader(f):
            if row['device_id']!=device: continue
            t = ts(row.get('response_timestamp') or row.get('cycle_started_at'))
            if not (start <= t <= end): continue
            cid=row['cycle_id']
            try: v=float(row['value'])
            except (ValueError,TypeError): continue
            cycles[cid][row['name']]=v
            times[cid]=min(times.get(cid,t),t)
    return [(times[c], d) for c,d in cycles.items()]

def load_cycles_jsonl(path, device, start, end):
    cycles=defaultdict(dict); times={}
    with gzip.open(path,'rt') as f:
        for line in f:
            d=json.loads(line)
            if d['device_id']!=device: continue
            t=ts(d.get('response_received_at') or d.get('request_started_at'))
            if not (start <= t <= end): continue
            cid=d['cycle_id']
            try: v=float(d['value'])
            except (ValueError,TypeError): continue
            cycles[cid][d['name']]=v
            times[cid]=min(times.get(cid,t),t)
    return [(times[c], d) for c,d in cycles.items()]

def mean(vals):
    vals=[v for v in vals if v is not None]
    return statistics.fmean(vals) if vals else None

def sd(vals):
    vals=[v for v in vals if v is not None]
    return statistics.pstdev(vals) if len(vals)>1 else (0.0 if vals else None)

def stat(vals):
    vals=[v for v in vals if v is not None]
    return {'n':len(vals),'mean':mean(vals),'std':sd(vals),'min':min(vals) if vals else None,'max':max(vals) if vals else None}

def derive(c):
    out=dict(c)
    def g(n): return c.get(n)
    pcc=g('pcc_active_power_total'); inv=g('inverter_active_power_total'); sysl=g('active_power_load_system_reported')
    out['pcc_import_pos'] = -pcc if pcc is not None else None
    out['inv_output_pos'] = inv
    out['implied_sysload_unclamped'] = (inv - pcc) if (inv is not None and pcc is not None) else None
    out['identity_residual_pcc_minus_inv_minus_sys'] = (pcc - (inv - sysl)) if None not in (pcc,inv,sysl) else None
    out['balance_inv_plus_grid_minus_loadeps'] = (inv - pcc - g('load_active_power_total')) if None not in (inv,pcc,g('load_active_power_total')) else None
    out['battery_vi'] = g('battery1_voltage')*g('battery1_current') if g('battery1_voltage') is not None and g('battery1_current') is not None else None
    out['battery_power_minus_vi'] = (g('battery1_power') - out['battery_vi']) if g('battery1_power') is not None and out['battery_vi'] is not None else None
    # per-phase derived
    phase_rows=[]
    for ph in ('l1','l2','l3'):
        v=g(f'ac_voltage_{ph}'); i=g(f'inverter_current_{ph}'); pi=g(f'inverter_active_power_{ph}')
        if v is not None and i is not None:
            S=v*i
            out[f'inv_S_{ph}']=S
            if pi is not None:
                out[f'inv_Q_{ph}']=math.sqrt(max(0.0,S*S-pi*pi))
                out[f'inv_pf_{ph}']=pi/S if S>0 else None
                out[f'inv_angle_{ph}']=math.degrees(math.acos(max(-1,min(1,pi/S)))) if S>0 else None
        v=g(f'ac_voltage_{ph}'); i=g(f'pcc_current_{ph}'); pp=g(f'pcc_active_power_{ph}')
        if v is not None and i is not None:
            S=v*i
            out[f'pcc_S_{ph}']=S
            if pp is not None:
                out[f'pcc_Q_{ph}']=math.sqrt(max(0.0,S*S-pp*pp))
                out[f'pcc_pf_{ph}']=pp/S if S>0 else None
                out[f'pcc_angle_{ph}']=math.degrees(math.acos(max(-1,min(1,pp/S)))) if S>0 else None
    return out

def corr(xs,ys):
    pairs=[(x,y) for x,y in zip(xs,ys) if x is not None and y is not None]
    if len(pairs)<3: return None
    mx=mean([p[0] for p in pairs]); my=mean([p[1] for p in pairs])
    num=sum((x-mx)*(y-my) for x,y in pairs)
    dx=math.sqrt(sum((x-mx)**2 for x,_ in pairs)); dy=math.sqrt(sum((y-my)**2 for _,y in pairs))
    return num/(dx*dy) if dx and dy else None

def analyze(label, cycles):
    rows=[derive(c) for _,c in cycles]
    keys=sorted({k for r in rows for k in r})
    # ignore noisy raw word strings etc; keep key stats
    summary={}
    for k in keys:
        vals=[r.get(k) for r in rows if isinstance(r.get(k),(int,float))]
        if vals: summary[k]=stat(vals)
    checks={}
    for k,expr in [
        ('identity_residual_pcc_minus_inv_minus_sys', lambda r:r.get('identity_residual_pcc_minus_inv_minus_sys')),
        ('balance_inv_plus_grid_minus_loadeps', lambda r:r.get('balance_inv_plus_grid_minus_loadeps')),
        ('battery_power_minus_vi', lambda r:r.get('battery_power_minus_vi')),
        ('implied_sysload_unclamped', lambda r:r.get('implied_sysload_unclamped')),
    ]:
        vals=[expr(r) for r in rows if expr(r) is not None]
        if vals:
            checks[k]={'mean':mean(vals),'mean_abs':mean([abs(v) for v in vals]),'max_abs':max(abs(v) for v in vals),'n':len(vals),
                       'within_10W_fraction':sum(abs(v)<=10 for v in vals)/len(vals),
                       'within_1W_fraction':sum(abs(v)<=1 for v in vals)/len(vals)}
    # fraction where system load ==0 and implied negative
    implied=[r.get('implied_sysload_unclamped') for r in rows]
    checks['implied_sysload_negative_fraction']=sum(v is not None and v<0 for v in implied)/len(rows)
    checks['system_load_zero_fraction']=sum(r.get('active_power_load_system_reported')==0 for r in rows)/len(rows)
    correlations={}
    for a,b in [('pcc_active_power_total','inverter_active_power_total'),
                ('pcc_active_power_total','active_power_load_system_reported'),
                ('pcc_active_power_total','load_active_power_total'),
                ('inverter_active_power_total','active_power_load_system_reported'),
                ('battery1_power','inverter_active_power_total'),
                ('battery1_power','pcc_active_power_total')]:
        correlations[f'{a}__{b}']=corr([r.get(a) for r in rows],[r.get(b) for r in rows])
    # unique step sizes / value distributions for PCC and battery
    def steps(key):
        xs=sorted(set(r.get(key) for r in rows if r.get(key) is not None))
        return xs
    summary['_value_sets']={'pcc_active_power_total':steps('pcc_active_power_total'),
                            'inverter_active_power_total':steps('inverter_active_power_total'),
                            'battery1_power':steps('battery1_power'),
                            'battery1_current':steps('battery1_current'),
                            'active_power_load_system_reported':steps('active_power_load_system_reported')}
    return {'n_cycles':len(rows),'first_time':min(t for t,_ in cycles).isoformat() if cycles else None,
            'last_time':max(t for t,_ in cycles).isoformat() if cycles else None,
            'summary':summary,'checks':checks,'correlations':correlations}, rows

def main():
    global E19, E21, OUT
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default=str(DEFAULT_EVIDENCE_ROOT))
    ap.add_argument('--output-dir', default=None)
    args = ap.parse_args()
    root = Path(args.evidence_root)
    E19 = root / 'experiment-20261219T102453Z-production-snapshot'
    E21 = root / 'experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z'
    OUT = Path(args.output_dir) if args.output_dir else root / 'research-analysis-output'
    OUT.mkdir(parents=True, exist_ok=True)
    windows={
      'ARI_S1_20261219': load_cycles_csv(E19/'ari_decoded.csv.gz','inverter_home',ts('2026-12-19T08:52:00+00:00'),ts('2026-12-19T09:00:00+00:00')),
      'ARI_L12_20261219': load_cycles_csv(E19/'ari_decoded.csv.gz','inverter_home',ts('2026-12-19T10:14:02+00:00'),ts('2026-12-19T10:25:13+00:00')),
      'LABOR_simultaneous_20261219': load_cycles_csv(E19/'labor_decoded.csv.gz','inverter_lab',ts('2026-12-19T10:14:02+00:00'),ts('2026-12-19T10:25:13+00:00')),
      'LABOR_C_20261221': load_cycles_jsonl(E21/'measurements.jsonl.gz','inverter_lab',ts('2026-12-21T20:22:49.5+00:00'),ts('2026-12-21T20:26:22+00:00')),
    }
    allout={}
    for label, cycles in windows.items():
        summary, rows = analyze(label, cycles)
        allout[label]=summary
        # sample CSV of key fields
        keys=['pcc_active_power_total','inverter_active_power_total','active_power_load_system_reported','load_active_power_total','battery1_power','battery1_voltage','battery1_current','pv1_power','pv2_power','dc_bus_voltage','implied_sysload_unclamped','identity_residual_pcc_minus_inv_minus_sys','balance_inv_plus_grid_minus_loadeps','battery_vi','pcc_Q_l1','pcc_Q_l2','pcc_Q_l3','pcc_angle_l1','inv_Q_l1','inv_Q_l2','inv_Q_l3']
        with open(OUT/f'{label}_cycles.csv','w',newline='') as f:
            w=csv.DictWriter(f,fieldnames=keys); w.writeheader()
            for r in rows: w.writerow({k:r.get(k) for k in keys})
    # decomposition B vs C
    def mm(label,k): return allout[label]['summary'][k]['mean']
    B='ARI_L12_20261219'; C='LABOR_C_20261221'
    decomp={
      'pcc_raw_B':mm(B,'pcc_active_power_total'),'pcc_raw_C':mm(C,'pcc_active_power_total'),
      'pcc_difference_B_minus_C':mm(B,'pcc_active_power_total')-mm(C,'pcc_active_power_total'),
      'pcc_import_difference':mm(B,'pcc_import_pos')-mm(C,'pcc_import_pos'),
      'inverter_raw_difference':mm(B,'inverter_active_power_total')-mm(C,'inverter_active_power_total'),
      'system_load_reported_difference':mm(B,'active_power_load_system_reported')-mm(C,'active_power_load_system_reported'),
      'system_load_unclamped_difference':mm(B,'implied_sysload_unclamped')-mm(C,'implied_sysload_unclamped'),
      'load_eps_difference':mm(B,'load_active_power_total')-mm(C,'load_active_power_total'),
      'battery_power_difference':mm(B,'battery1_power')-mm(C,'battery1_power'),
      'battery_vi_difference':mm(B,'battery_vi')-mm(C,'battery_vi'),
      'phase_pcc_diff_l1':mm(B,'pcc_active_power_l1')-mm(C,'pcc_active_power_l1'),
      'phase_pcc_diff_l2':mm(B,'pcc_active_power_l2')-mm(C,'pcc_active_power_l2'),
      'phase_pcc_diff_l3':mm(B,'pcc_active_power_l3')-mm(C,'pcc_active_power_l3'),
    }
    allout['_decomposition_B_minus_C']=decomp
    (OUT/'pcc_balance_analysis.json').write_text(json.dumps(allout,indent=2))
    print(json.dumps(decomp,indent=2))
    for label in windows:
        print('\n==',label,'n=',allout[label]['n_cycles'])
        print('checks:',json.dumps(allout[label]['checks'],indent=2))
        print('correlations:',json.dumps(allout[label]['correlations'],indent=2))
        for k in ['pcc_S_l1','pcc_S_l2','pcc_S_l3','pcc_Q_l1','pcc_Q_l2','pcc_Q_l3','pcc_angle_l1','pcc_angle_l2','pcc_angle_l3',
                  'inv_S_l1','inv_S_l2','inv_S_l3','inv_Q_l1','inv_Q_l2','inv_Q_l3','inv_angle_l1','inv_angle_l2','inv_angle_l3','battery_vi']:
            if k in allout[label]['summary']:
                s=allout[label]['summary'][k]; print(f"  {k:18s} mean={s['mean']:.3f} sd={s['std']:.3f}")

if __name__=='__main__': main()
