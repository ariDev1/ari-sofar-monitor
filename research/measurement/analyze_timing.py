#!/usr/bin/env python3
"""Read-only timing evidence from preserved ARI/Labor experiments and DS static call sites.
Outputs ../output/timing_summary.json. No device/service access."""
import argparse, csv, gzip, json, statistics
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / '.private-evidence'
E19 = E21 = OUT = None

def ts(s): return datetime.fromisoformat(s.replace('Z','+00:00'))

def load_ari_battery():
    rows=[]
    with gzip.open(E19/'ari_decoded.csv.gz','rt',newline='') as f:
        for r in csv.DictReader(f):
            if r['device_id']=='inverter_home' and r['name']=='battery1_power':
                rows.append((ts(r['response_timestamp']), float(r['value'])))
    return sorted(set(rows))

def load_labor_battery():
    rows=[]
    with gzip.open(E21/'measurements.jsonl.gz','rt') as f:
        for line in f:
            d=json.loads(line)
            if d['device_id']=='inverter_lab' and d['name']=='battery1_power':
                rows.append((ts(d['response_received_at']), float(d['value'])))
    return sorted(set(rows))

def cycle_intervals_csv(path, device, start, end):
    times={}
    with gzip.open(path,'rt',newline='') as f:
        for r in csv.DictReader(f):
            if r['device_id']!=device: continue
            t=ts(r['response_timestamp'])
            if start<=t<=end:
                times[r['cycle_id']]=min(times.get(r['cycle_id'],t),t)
    xs=sorted(times.values())
    dif=[(xs[i+1]-xs[i]).total_seconds() for i in range(len(xs)-1)]
    return {'n_cycles':len(xs),'median_s':statistics.median(dif),'mean_s':statistics.fmean(dif),
            'min_s':min(dif),'p10_s':sorted(dif)[len(dif)//10],'p90_s':sorted(dif)[9*len(dif)//10],'max_s':max(dif)}

def cycle_intervals_jsonl(path, device, start, end):
    times={}
    with gzip.open(path,'rt') as f:
        for line in f:
            d=json.loads(line)
            if d['device_id']!=device: continue
            t=ts(d['response_received_at'])
            if start<=t<=end:
                times[d['cycle_id']]=min(times.get(d['cycle_id'],t),t)
    xs=sorted(times.values())
    dif=[(xs[i+1]-xs[i]).total_seconds() for i in range(len(xs)-1)]
    return {'n_cycles':len(xs),'median_s':statistics.median(dif),'mean_s':statistics.fmean(dif),
            'min_s':min(dif),'p10_s':sorted(dif)[len(dif)//10],'p90_s':sorted(dif)[9*len(dif)//10],'max_s':max(dif)}

def first_response(rows, t0, predicate):
    for t,v in rows:
        if t>=t0 and predicate(v):
            return t,v
    return None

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
    ari_bat=load_ari_battery()
    labor_bat=load_labor_battery()

    def sample_before(rows,t):
        xs=[v for tt,v in rows if tt<t]
        return xs[-1] if xs else None
    def sample_after(rows,t,pred):
        for tt,v in rows:
            if tt>=t and pred(v):
                return tt,v
        return None

    # Selected verified Passive schedule command events (preserved timestamps).
    ari_events=[
        ('2026-12-19T10:12:39.283112+00:00','Blo 320 Bup 400','explicit 0/320/400 trigger',lambda v:v>=320.0),
        ('2026-12-19T10:14:01.705502+00:00','Blo 50 Bup 400','explicit 0/50/400 lower bound',lambda v:v==50.0),
    ]
    ari_trans=[]
    for tstr,label,desc,pred in ari_events:
        t=ts(tstr); hit=sample_after(ari_bat,t,pred)
        ari_trans.append({'command_time':tstr,'change':label,'description':desc,
                          'battery_before':sample_before(ari_bat,t),
                          'next_sample':({'time':sample_after(ari_bat,t,lambda v:True)[0].isoformat(),
                                          'battery_w':sample_after(ari_bat,t,lambda v:True)[1],
                                          'delay_s':(sample_after(ari_bat,t,lambda v:True)[0]-t).total_seconds()}
                                         if sample_after(ari_bat,t,lambda v:True) else None),
                          'first_target_sample':({'time':hit[0].isoformat(),'battery_w':hit[1],
                                                  'delay_s':(hit[0]-t).total_seconds()} if hit else None)})
    # ARI pre-trigger checks: battery range during 10:04:18-10:12:39 under earlier setpoint writes
    pre=[v for tt,v in ari_bat if ts('2026-12-19T10:04:18+00:00')<=tt<ts('2026-12-19T10:12:39+00:00')]
    pre_summary={'window':'2026-12-19T10:04:18..10:12:39 UTC','battery_w_min':min(pre),'battery_w_max':max(pre),
                 'battery_w_mean':statistics.fmean(pre),'n':len(pre),
                 'note':'Earlier schedule writes included Blo=50,15,30,100 and Gdes 10/100/-53/400; battery stayed far below Blo until the 10:12:39 Blo=320/Bup=400 write.'}

    labor_cmds=[]
    with gzip.open(E21/'physical_commands.jsonl.gz','rt') as f:
        for line in f:
            d=json.loads(line)
            if d.get('command_type')!='prepare_combined_passive_target': continue
            pl=json.loads(d['payload_json']); t=ts(d['recorded_at'])
            if ts('2026-12-21T20:17:20+00:00')<=t<=ts('2026-12-21T20:23:00+00:00'):
                labor_cmds.append((t,pl.get('proposed_value')))
    labor_trans=[]
    for t,pv in labor_cmds:
        if not isinstance(pv,dict): continue
        blo=pv.get('blo_w')
        pred=(lambda v,b=blo: v>=0.9*b) if blo else (lambda v: True)
        hit=sample_after(labor_bat,t,pred)
        eq=sample_after(labor_bat,t,lambda v: v==blo) if blo is not None else None
        nxt=sample_after(labor_bat,t,lambda v:True)
        labor_trans.append({'command_time':t.isoformat(),'proposed':pv,
                            'battery_before':sample_before(labor_bat,t),
                            'next_sample':({'time':nxt[0].isoformat(),'battery_w':nxt[1],'delay_s':(nxt[0]-t).total_seconds()} if nxt else None),
                            'first_ge_0.9_blo':({'time':hit[0].isoformat(),'battery_w':hit[1],'delay_s':(hit[0]-t).total_seconds()} if hit else None),
                            'first_equal_blo':({'time':eq[0].isoformat(),'battery_w':eq[1],'delay_s':(eq[0]-t).total_seconds()} if eq else None)})

    out={
      'static_call_sites':{
        'v120_loop_entry':'0x8F154','v120_regulation_call':'0x8F167 -> 0x87BA5',
        'v112_loop_entry':'0x8EE54','v112_regulation_call':'0x8EE67 -> 0x88507',
        'gate_call_before_regulation':'0x8F15F/0x8EE5F -> 0x8803E/0x88096; regulation call skipped if non-zero; observed returns 0 only when 3C1@2C bit0=0',
        'explicit_delay_instruction_in_loop':'none located (free-running background loop calling ~17 functions per iteration; no idle/delay opcode located)',
        'loop_counters':'hysteresis 500 passes, target dwell 600 passes, update divider 5/50 passes, ramp 0.7/pass, filter 0.05/pass, slew 445/pass, factor 0.002/pass, CHINT average 500 DM samples; pass/sample rate not statically calibrated to seconds',
      },
      'telemetry_cadence':{
        'ari_L12_20261219':cycle_intervals_csv(E19/'ari_decoded.csv.gz','inverter_home',ts('2026-12-19T10:14:02+00:00'),ts('2026-12-19T10:25:13+00:00')),
        'labor_C_20261221':cycle_intervals_jsonl(E21/'measurements.jsonl.gz','inverter_lab',ts('2026-12-21T20:22:49.5+00:00'),ts('2026-12-21T20:26:22+00:00')),
      },
      'ari_20261219_selected_transitions':ari_trans,
      'ari_20261219_pre_trigger_summary':pre_summary,
      'labor_20261221_transitions':labor_trans,
      'limits':'Response delays include host polling/telemetry cadence (~0.77 s cycle median), DS control/plant response and command write/readback latency; they are not a measurement of DS pass period.'
    }
    (OUT/'timing_summary.json').write_text(json.dumps(out,indent=2))
    print(json.dumps(out,indent=2))

if __name__=='__main__': main()
