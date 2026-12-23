"""Offline comparison of V120005 and V112351. Python 3.10+ standard library.
Run python3 sofar_matched_feedback.py for the analytical checks.
Append --repo /path/to/ari-sofar-monitor for the dynamic simulation checks.
Reference: ariDev1/ari-sofar-monitor, research/external-energy-management,
docs/research/ds-regulation-sign-regions-20261223.md and
research/models/simulate_ds_passive.py. No live data or hardware access.

Restricted matched-feedback baseline (explicit assumptions):
  * Self-use mode 0 symmetric bounds [-10000, +10000] W, Gdes = P4 = P5 = 0;
  * default helper/factor flags, zero scale state, z = w = c = 0, offsets zero;
  * common P1 phase sum X enters x only (no firmware-specific x correction);
  * same phase products P2 phases enter both variants; V120 uses signed sum S,
    V112 uses sum of absolute phases A; common additive correction k enters y
    only and a common nonnegative channel sum b enters both outputs;
  * q(w) = 10*trunc(w/10) models the signed 10 W packet truncation.
Outputs are regulator arguments, not battery watts. A negative argument is
charge-side in the model. This model cannot identify hidden runtime states or
the full firmware installation (which also has Passive bounds, offsets, scale,
helper flags, CAN/ADC corrections and per-channel state).
"""
import argparse
import itertools
import math
import sys
from collections import Counter
from pathlib import Path

def q(w):
    return 10 * math.trunc(w / 10)

def matched_pair(X, phases, k=0, b=0):
    """Return (F120, F112) under the restricted matched-feedback assumptions."""
    x = q(X)
    signed = sum(phases)
    absolute = sum(map(abs, phases))
    y120 = q(X - signed + k)
    y112 = q(X - absolute + k)
    clip = lambda a: max(-10000, min(10000, a))
    return clip(x - 2*y120 - b), clip(2*(x-y112) - b)


pair = matched_pair

def analytical():
    # 21 total P1 levels and 11^3 signed P2 triples. No sampling probabilities.
    counts = Counter()
    sign_pairs = Counter()
    for X in range(-200,201,20):
        for p in itertools.product(range(-100,101,20), repeat=3):
            a,c = pair(X,p)
            # On the 20 W grid q is exact; q(X-A)=X-A and q(X-S)=X-S.
            assert c == 2*sum(map(abs,p))
            assert a == 2*sum(p)-X
            counts['total'] += 1
            counts['V120 positive, V112 negative'] += int(a>0>c)
            counts['V120 negative, V112 positive'] += int(a<0<c)
            sa = (a > 0) - (a < 0)
            sc = (c > 0) - (c < 0)
            sign_pairs[f'{sa},{sc}'] += 1
    result = {
        'counts': dict(counts),
        'sign_pairs': dict(sign_pairs),
        'illustrations': {},
        'history_checks': {},
    }
    print(dict(counts))
    print('sign pairs',dict(sign_pairs))
    # Verify monotonic argument on off-grid and sub-LSB examples.
    for X in range(-205,206):
        for A in range(0,331):
            assert q(X) >= q(X-A)
    print('Off-grid monotonicity checks passed',411*331)
    # A shift can re-open the region. Synthetic illustration only.
    for k,b in ((0,0),(40,0),(0,80)):
        val = pair(-60,(10,10,10),k,b)
        result['illustrations'][f'k={k},b={b}'] = val
        print('X=-60 P2=(10,10,10) k,b',k,b,'=>',val)
    # With common additive k and b, A >= S implies y120 >= y112, so
    # F120 - F112 <= -q(X) even with truncation. A nonnegative x therefore
    # excludes F120>0>F112; variant-specific x corrections are outside this
    # restricted model.
    n=0
    for X,p,k,b in itertools.product(range(0,201,7),
            itertools.product((-61,-1,0,23,56),repeat=3),
            (-105,-20,0,33,120),(0,40,80,170)):
        a,c=pair(X,p,k,b)
        assert a-c <= -q(X)  # all selected magnitudes below clipping
        n+=1
    print('Nonnegative X, shared hidden terms checked',n)
    result['nonnegative_x_cases'] = n
    # Historical mean values from research reports, no independent calibration.
    # Residual assumes synchronized channels and the same inverter boundary.
    for name,pv,bat,ac,bus in [
        ('ARI historical Self-use 09:25',0,-51.67,73.93,671.06),
        ('Labor Phase C',0,77.67,-59.64,692.21),
        ('ARI DC Passive',187.82,200,-17.01,672.12),
        ('ARI DC Self-use',193,90.59,75.59,None)]:
        residual = round(bat+ac-pv,2)
        result['history_checks'][name] = {'signed_residual_w': residual, 'bus_v': bus}
        print(name,'bus V',bus,'signed residual W',residual)
    # Extreme upper bound on energy released per mF by a full bus collapse.
    j_per_mf = round(0.5*0.001*692.21**2,2)
    equiv_f = round(2*18.03*248.507/692.21**2,5)
    result['bus_scale'] = {'joules_per_mf_at_692_21_v': j_per_mf,
                           'equivalent_f_for_18_03w_248_507s_to_zero_v': equiv_f}
    print('At 692.21 V, joules per mF',j_per_mf)
    print('Equivalent F for 18.03 W over 248.507 s down to zero V', equiv_f)
    return result

def dynamic(repo):
    sys.path.insert(0,str(repo.resolve()/'research/models'))
    import simulate_ds_passive as ds
    cases = 0
    for X,p in itertools.product([-73,-60,0,74,200],
                                 [(0,0,0),(10,10,10),(-30,20,10),(-54,-52,-55)]):
        for k,b in [(0,0),(40,0),(0,80)]:
            for v,want in zip(('v120','v112'),pair(X,p,k,b)):
                ph=ds.p1_p2_phase_model(v,[X,0,0],p)
                total=ph['corrected_total']+k
                page=({'p17_22':X,'p17_2c':total} if v=='v120'
                      else {'p17_20':X,'p17_2a':total})
                words=ds.mode0_packet_words_from_p17(v,page)
                inp=ds.reginput_from_feedback(ds.ds_feedback_from_mode0(v,words),b=b)
                actual=ds.steady(v,0,-10000,10000,inp,passes=1500).final_arg
                assert abs(actual-want)<1e-5,(v,X,p,k,b,actual,want)
                cases+=1
    print('Phase -> packet -> regulator checks passed',cases)
    result = {'phase_packet_regulator_cases': cases, 'history': {}, 'allocator': {}}
    # Same final schedule, different history. No mapping of loop passes to seconds.
    for v in ('v120','v112'):
        for helper in (0,1):
            pass50 = {}
            for levels in ([50],[350,150,50]):
                s=ds.State(f146=[2.5]*4)
                row=[]
                for lo in levels:
                    getattr(ds,'handler_'+v)(s,400,lo,0)
                    for i in range(1,1501):
                        getattr(ds,'reg_'+v)(s,ds.RegInput(),{'bit3c5_7':helper})
                        if i in (1,5,50,1500):
                            row.append(round(s.final_arg,3))
                pass50[tuple(levels)] = row[-2]
                print(v,'array flag',helper,'Blo sequence',levels,'final stage passes 1/5/50/1500',row[-4:])
                assert abs(s.final_arg-(-10 if helper else -50))<1e-5
                result['history'][f'{v}_helper{helper}_levels{levels}'] = {
                    'pass1_pass5_pass50_pass1500': row[-4:]}
            assert pass50[(50,)] == pass50[(350,150,50)]
        for arg in (-50,50):
            s=ds.State()
            limits=ds.allocator_limits(s,v,arg,{'b3b9_1e':-20})
            print(v,'argument',arg,'initial modeled limits',limits)
            assert limits['charge_limit']<0<limits['discharge_limit']
            result['allocator'][f'{v}_{arg}'] = limits
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo',type=Path)
    args=parser.parse_args()
    if not __debug__:
        raise RuntimeError('Run without -O so checks are enabled')
    analytical()
    if args.repo:
        dynamic(args.repo)
