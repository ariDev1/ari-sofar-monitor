"""Read-only PCC/LOAD/inverter/DC/PV/battery correlation and ARI/Labor window comparison.

Inputs are preserved decoded exports only (no production DB/transport access).
Decoded values and original raw words stay separate; correlations are same-cycle
associations, not simultaneous measurements or causal evidence.
"""
from __future__ import annotations
import argparse, csv, gzip, json, math, statistics
from collections import defaultdict, Counter
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / '.private-evidence' / 'experiment-20261219T144857Z-state-dependent-passive'
BASE = OUT = None
NAMES = [
    'pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3',
    'pcc_reactive_power_total','pcc_reactive_power_l1','pcc_reactive_power_l2','pcc_reactive_power_l3',
    'pcc_current_l1','pcc_current_l2','pcc_current_l3',
    'inverter_active_power_total','inverter_active_power_l1','inverter_active_power_l2','inverter_active_power_l3',
    'inverter_reactive_power_total','inverter_apparent_power_total_reported',
    'load_active_power_total','load_active_power_l1','load_active_power_l2','load_active_power_l3',
    'active_power_load_system_reported','active_power_external_generation_reported',
    'pv1_power','pv2_power','dc_bus_voltage',
    'battery1_power','battery1_current','battery1_voltage','battery1_soc','battery1_temperature',
    'inverter_operating_state','pcc_apparent_power_total_reported','power_factor_total_reported',
]
PHASE_WINDOWS = [
    # id, label, start, end (stable portions from prior verified analysis)
    ('P1','Self-use baseline','2026-12-19T14:49:11.760194+00:00','2026-12-19T14:52:31.278682+00:00'),
    ('P2','Passive 0/50/400','2026-12-19T14:52:43.978227+00:00','2026-12-19T14:55:53.380575+00:00'),
    ('P3','Passive 0/50/200','2026-12-19T14:56:03.380575+00:00','2026-12-19T14:59:01.632234+00:00'),
    ('P4','Passive 0/100/200','2026-12-19T14:59:11.632234+00:00','2026-12-19T15:02:05.347648+00:00'),
    ('P5','Passive 0/100/400','2026-12-19T15:02:15.347648+00:00','2026-12-19T15:05:08.807646+00:00'),
    ('P6','Passive 0/50/400','2026-12-19T15:05:18.807646+00:00','2026-12-19T15:08:13.113692+00:00'),
    ('P7','Restored Self-use','2026-12-19T15:08:31.381589+00:00','2026-12-19T15:11:22.225609+00:00'),
]

def dt(s):
    if s is None: return None
    return datetime.fromisoformat(s)

def load(device):
    path = BASE / f'{device}_decoded.csv.gz'
    cycles = {}
    raw_addresses = defaultdict(set)
    cats = Counter()
    with gzip.open(path, 'rt', newline='') as f:
        for row in csv.DictReader(f):
            cid = row['cycle_id']
            c = cycles.get(cid)
            if c is None:
                c = cycles[cid] = {
                    'cycle_id': cid, 'start': dt(row['cycle_started_at']),
                    'first_resp': dt(row['response_timestamp']),
                    'last_resp': dt(row['response_timestamp']),
                    'values': {}, 'raw': {}, 'resp': {}, 'names': Counter(),
                }
            rt = dt(row['response_timestamp'])
            if rt and (c['first_resp'] is None or rt < c['first_resp']): c['first_resp'] = rt
            if rt and (c['last_resp'] is None or rt > c['last_resp']): c['last_resp'] = rt
            n = row['name']
            c['names'][n] += 1
            raw_addresses[n].add(int(row['register_address']))
            cats[(n, row['catalogue_id'], row['catalogue_version'], row['decoder_version'], row['semantic_status'], row['validation_status'], row['sign_status'])] += 1
            # preserve exact original register words text
            c['raw'][n] = row['original_register_words']
            try:
                c['values'][n] = None if row['value'] in ('', 'None', 'null') else float(row['value'])
            except ValueError:
                c['values'][n] = row['value']
            c['resp'][n] = rt
    recs = sorted(cycles.values(), key=lambda x: (x['start'] or x['first_resp']))
    return recs, raw_addresses, cats

def finite(x):
    return isinstance(x,(int,float)) and math.isfinite(x)

def mean(vals):
    vals=[float(v) for v in vals if finite(v)]
    return statistics.fmean(vals) if vals else None

def sd(vals):
    vals=[float(v) for v in vals if finite(v)]
    return statistics.stdev(vals) if len(vals)>1 else None

def q(vals,p):
    vals=sorted(float(v) for v in vals if finite(v))
    if not vals: return None
    k=(len(vals)-1)*p; f=math.floor(k); c=math.ceil(k)
    return vals[f] if f==c else vals[f]*(c-k)+vals[c]*(k-f)

def corr(a,b):
    pairs=[(float(x),float(y)) for x,y in zip(a,b) if finite(x) and finite(y)]
    if len(pairs)<3: return None, len(pairs)
    xs=[p[0] for p in pairs]; ys=[p[1] for p in pairs]
    mx=statistics.fmean(xs); my=statistics.fmean(ys)
    num=sum((x-mx)*(y-my) for x,y in pairs)
    dx=math.sqrt(sum((x-mx)**2 for x in xs)); dy=math.sqrt(sum((y-my)**2 for y in ys))
    return (num/(dx*dy) if dx and dy else None), len(pairs)

def series(recs, name, start=None, end=None):
    out=[]
    for r in recs:
        t=r['start'] or r['first_resp']
        if start and t<start: continue
        if end and t>end: continue
        v=r['values'].get(name)
        if finite(v): out.append((t,float(v)))
    return out

def stats(vals):
    vals=[float(v) for v in vals if finite(v)]
    if not vals: return {'n':0}
    return {'n':len(vals),'mean':mean(vals),'median':statistics.median(vals),'sd':sd(vals),
            'min':min(vals),'max':max(vals),'p05':q(vals,.05),'p95':q(vals,.95)}

def cycles_in(recs,start,end):
    return [r for r in recs if (r['start'] or r['first_resp'])>=start and (r['start'] or r['first_resp'])<end]

def corr_matrix(recs, names, start=None, end=None):
    rows=cycles_in(recs,start,end) if (start and end) else recs
    out={}
    for a in names:
        out[a]={}
        va=[r['values'].get(a) for r in rows]
        for b in names:
            vb=[r['values'].get(b) for r in rows]
            r,n=corr(va,vb)
            out[a][b]={'r':r,'n':n}
    return out

def describe_device(device, recs):
    out={'device':device,'cycles':len(recs)}
    ts=[r['start'] or r['first_resp'] for r in recs]
    out['first_cycle']=min(ts).isoformat() if ts else None
    out['last_cycle']=max(ts).isoformat() if ts else None
    if len(ts)>1:
        gaps=[(b-a).total_seconds() for a,b in zip(sorted(ts)[:-1],sorted(ts)[1:])]
        out['cycle_gap_s']={'median':statistics.median(gaps),'mean':mean(gaps),'min':min(gaps),'max':max(gaps)}
    out['metrics']={}
    for n in NAMES:
        vals=[r['values'].get(n) for r in recs]
        out['metrics'][n]=stats(vals)
    # derived consistency of phase/total
    for label,total,phases in [
        ('pcc','pcc_active_power_total',['pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3']),
        ('inverter','inverter_active_power_total',['inverter_active_power_l1','inverter_active_power_l2','inverter_active_power_l3']),
        ('load','load_active_power_total',['load_active_power_l1','load_active_power_l2','load_active_power_l3'])]:
        diffs=[]; spreads=[]; sums=[]
        for r in recs:
            vals=[r['values'].get(p) for p in phases]
            tot=r['values'].get(total)
            if all(finite(v) for v in vals) and finite(tot):
                s=sum(vals); sums.append(s); diffs.append(tot-s); spreads.append(max(vals)-min(vals))
        out[f'{label}_phase_consistency']={
            'n':len(diffs),
            'total_minus_phase_sum':stats(diffs),
            'phase_move_sum':stats(sums),
            'phase_spread_max_min':stats(spreads),
        }
    # raw word span / unique sample count
    out['raw_word_examples']={n: sorted({r['raw'].get(n) for r in recs if r['raw'].get(n) is not None})[:12] for n in ['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3','load_active_power_total','inverter_active_power_total','battery1_power','pv1_power','dc_bus_voltage']}
    return out

def phase_summary(recs, device):
    res=[]
    for pid,label,s,e in PHASE_WINDOWS:
        ss,ee=dt(s),dt(e)
        rows=cycles_in(recs,ss,ee)
        entry={'phase':pid,'label':label,'device':device,'start':s,'end':e,'cycles':len(rows),'metrics':{}}
        for n in NAMES:
            vals=[r['values'].get(n) for r in rows]
            st=stats(vals)
            if st['n']: entry['metrics'][n]=st
        # common computed relations
        entry['derived']={}
        for label2,total,phases in [('pcc','pcc_active_power_total',['pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3']),('inverter','inverter_active_power_total',['inverter_active_power_l1','inverter_active_power_l2','inverter_active_power_l3']),('load','load_active_power_total',['load_active_power_l1','load_active_power_l2','load_active_power_l3'])]:
            diffs=[]; spreads=[]
            for r in rows:
                vals=[r['values'].get(p) for p in phases]; tot=r['values'].get(total)
                if all(finite(v) for v in vals) and finite(tot):
                    diffs.append(tot-sum(vals)); spreads.append(max(vals)-min(vals))
            entry['derived'][label]={'total_minus_phase_sum_mean':mean(diffs),'max_abs_diff':max((abs(x) for x in diffs),default=None),'phase_spread_mean':mean(spreads)}
        res.append(entry)
    return res

def pair_nearest(a_recs,b_recs,start,end,max_tol=2.5):
    # pair cycle start timestamps nearest within tolerance, one-to-one greedy by nearest
    a=[(r['start'] or r['first_resp'],r) for r in cycles_in(a_recs,start,end)]
    b=[(r['start'] or r['first_resp'],r) for r in cycles_in(b_recs,start,end)]
    # simple two-pointer nearest; report offsets
    pairs=[]; used=set()
    b_times=[x[0] for x in b]
    import bisect
    for ta,ra in a:
        i=bisect.bisect_left(b_times,ta)
        candidates=[j for j in (i-1,i) if 0<=j<len(b)]
        j=min(candidates,key=lambda j:abs((b_times[j]-ta).total_seconds())) if candidates else None
        if j is None or j in used: continue
        off=(b_times[j]-ta).total_seconds()
        if abs(off)<=max_tol:
            used.add(j); pairs.append((ta,b[j][0],off,ra,b[j][1]))
    return pairs

def main():
    global BASE, OUT
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--data-dir', default=str(DEFAULT_DATA_DIR),
                    help='directory containing ari_decoded.csv.gz and labor_decoded.csv.gz')
    ap.add_argument('--output-dir', default=None,
                    help='output directory (default: <data-dir>/research-analysis-output)')
    args = ap.parse_args()
    BASE = Path(args.data_dir)
    OUT = Path(args.output_dir) if args.output_dir else BASE / 'research-analysis-output'
    OUT.mkdir(parents=True, exist_ok=True)
    data={}
    meta={}
    for dev in ('ari','labor'):
        recs, raw_addresses, cats = load(dev)
        data[dev]=recs
        meta[dev]={'raw_addresses':{k:sorted(v) for k,v in raw_addresses.items()},
                   'catalogue_provenance':[{'name':k[0],'catalogue_id':k[1],'catalogue_version':k[2],'decoder_version':k[3],'semantic_status':k[4],'validation_status':k[5],'sign_status':k[6],'rows':v} for k,v in sorted(cats.items())]}
    summary={
        'contract':'pcc_chint_correlation_and_sync_analysis_v1',
        'inputs':{'base':str(BASE),'note':'Preserved decoded/raw exports only; same-cycle association, not simultaneous measurement or causality.'},
        'devices':{dev:describe_device(dev,data[dev]) for dev in ('ari','labor')},
        'phase_summaries':{dev:phase_summary(data[dev],dev) for dev in ('ari','labor')},
        'metadata':meta,
    }
    # correlation matrices on ARI full retained, ARI P1-P7 stable, and Labor full
    key_names=['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3',
               'inverter_active_power_total','inverter_active_power_l1','inverter_active_power_l2','inverter_active_power_l3',
               'load_active_power_total','load_active_power_l1','load_active_power_l2','load_active_power_l3',
               'pcc_current_l1','pcc_current_l2','pcc_current_l3','pcc_reactive_power_total',
               'inverter_reactive_power_total','dc_bus_voltage','pv1_power','pv2_power',
               'battery1_power','battery1_current','battery1_voltage','battery1_soc','battery1_temperature',
               'active_power_load_system_reported','active_power_external_generation_reported','inverter_operating_state']
    summary['correlations']={
        'ari_full':corr_matrix(data['ari'],key_names),
        'labor_full':corr_matrix(data['labor'],key_names),
        'ari_phases':{},
        'labor_phases':{},
    }
    for pid,label,s,e in PHASE_WINDOWS:
        ss,ee=dt(s),dt(e)
        summary['correlations']['ari_phases'][pid]=corr_matrix(data['ari'],key_names,ss,ee)
        summary['correlations']['labor_phases'][pid]=corr_matrix(data['labor'],key_names,ss,ee)
    # paired timing/descriptive overlap for P1-P7 and full retained overlap
    summary['sync_pairing']={}
    for label,s,e in [('full_retained',None,None)]+[(pid,s,e) for pid,_,s,e in PHASE_WINDOWS]:
        if s:
            pairs=pair_nearest(data['ari'],data['labor'],dt(s),dt(e),2.5)
        else:
            a_start=min(r['start'] or r['first_resp'] for r in data['ari'])
            b_start=min(r['start'] or r['first_resp'] for r in data['labor'])
            a_end=max(r['start'] or r['first_resp'] for r in data['ari'])
            b_end=max(r['start'] or r['first_resp'] for r in data['labor'])
            pairs=pair_nearest(data['ari'],data['labor'],max(a_start,b_start),min(a_end,b_end),2.5)
        offs=[p[2] for p in pairs]
        metrics={}
        for name in ['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3','inverter_active_power_total','load_active_power_total','load_active_power_l1','load_active_power_l2','load_active_power_l3','battery1_power','pv1_power','dc_bus_voltage','pcc_current_l1','pcc_current_l2','pcc_current_l3']:
            a=[p[3]['values'].get(name) for p in pairs]
            b=[p[4]['values'].get(name) for p in pairs]
            r,n=corr(a,b)
            metrics[name]={'paired_n':n,'pearson_r':r,
                'ari_mean':mean(a),'labor_mean':mean(b),
                'paired_mean_diff_ari_minus_labor':(mean([x for x in a if finite(x)])-mean([x for x in b if finite(x)])) if any(finite(x) for x in a) and any(finite(x) for x in b) else None}
        summary['sync_pairing'][label]={
            'paired_cycles':len(pairs),
            'ari_cycles_in_window':len(cycles_in(data['ari'],dt(s) if s else max(min(r['start'] or r['first_resp'] for r in data['ari']),min(r['start'] or r['first_resp'] for r in data['labor'])),dt(e) if e else min(max(r['start'] or r['first_resp'] for r in data['ari']),max(r['start'] or r['first_resp'] for r in data['labor'])))),
            'labor_cycles_in_window':len(cycles_in(data['labor'],dt(s) if s else max(min(r['start'] or r['first_resp'] for r in data['ari']),min(r['start'] or r['first_resp'] for r in data['labor'])),dt(e) if e else min(max(r['start'] or r['first_resp'] for r in data['ari']),max(r['start'] or r['first_resp'] for r in data['labor'])))),
            'offset_s_ari_to_labor':stats(offs),
            'metrics':metrics,
        }
    # output JSON compact (strip redundant metadata? keep) and selected CSV correlation tables
    out_path=OUT/'pcc_correlation_sync_summary.json'
    out_path.write_text(json.dumps(summary,indent=2,sort_keys=True,default=str))
    # CSV full key correlation rows
    with (OUT/'pcc_correlation_matrix_full.csv').open('w',newline='') as f:
        w=csv.writer(f); w.writerow(['device','series_a','series_b','pearson_r','n'])
        for dev in ('ari','labor'):
            for a in key_names:
                for b in key_names:
                    cell=summary['correlations'][f'{dev}_full'][a][b]
                    w.writerow([dev,a,b,cell['r'],cell['n']])
    # CSV phase window summary selected metrics
    with (OUT/'pcc_phase_summary.csv').open('w',newline='') as f:
        w=csv.writer(f); w.writerow(['device','phase','label','cycles']+sum(([f'{n}_mean',f'{n}_sd',f'{n}_min',f'{n}_max'] for n in ['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3','inverter_active_power_total','load_active_power_total','battery1_power','pv1_power','dc_bus_voltage','battery1_soc','battery1_temperature']),[]))
        for dev in ('ari','labor'):
            for e in summary['phase_summaries'][dev]:
                row=[dev,e['phase'],e['label'],e['cycles']]
                for n in ['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3','inverter_active_power_total','load_active_power_total','battery1_power','pv1_power','dc_bus_voltage','battery1_soc','battery1_temperature']:
                    st=e['metrics'].get(n) or {}
                    row += [st.get('mean'),st.get('sd'),st.get('min'),st.get('max')]
                w.writerow(row)
    print('wrote',out_path)
    print(json.dumps({
        'ari_cycles':len(data['ari']),'labor_cycles':len(data['labor']),
        'ari_metrics':{k:summary['devices']['ari']['metrics'][k] for k in ['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3','pcc_reactive_power_total','inverter_active_power_total','inverter_reactive_power_total','load_active_power_total','battery1_power','pv1_power','dc_bus_voltage','battery1_soc','battery1_temperature']},
        'labor_metrics':{k:summary['devices']['labor']['metrics'][k] for k in ['pcc_active_power_total','pcc_active_power_l1','pcc_active_power_l2','pcc_active_power_l3','pcc_reactive_power_total','inverter_active_power_total','inverter_reactive_power_total','load_active_power_total','battery1_power','pv1_power','dc_bus_voltage','battery1_soc','battery1_temperature']},
        'sync_pairing_full':summary['sync_pairing']['full_retained'],
    },indent=2,default=str))

if __name__=='__main__':
    main()
