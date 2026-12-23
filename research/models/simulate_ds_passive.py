"""Offline static-model replay for SOFAR HYD DS Passive handler/regulation divergence.
Research artifact only; not part of repository, no device I/O.
Equations transcribed from V120005/V112351 ESHV_DS.bin disassembly (2026-12-21).
2026-12-22 update: adds explicit DM p17 -> 0x4D03 mode-0 packet -> DS 3B7
builder/parser/quantisation model (--active-feedback) alongside the preserved
--extended sweep. Feedback/flag inputs are synthetic because internal DS
signals are not in Modbus telemetry.
"""
from dataclasses import dataclass, field, asdict
import json, math, sys

# ---------------- DM CHINT decode / 0x4D03 mode-2 PCC model ----------------
@dataclass
class ChintRaw:
    """Raw DTSU666 words read by DM: 0x0006 IrAt, 0x0007 UrAt, then
    0x200C..0x2021 as 11 big-endian F32 values."""
    slot: int = 0
    ir_at: int = 1       # raw I16
    ur_at: int = 10      # raw I16; parser stores 0.1*ur_at
    ia: float = 0.0      # raw F32 0x200C
    ib: float = 0.0
    ic: float = 0.0
    pt: float = 0.0      # decoded but not consumed by 91726/90663/89952
    pa: float = 0.0
    pb: float = 0.0
    pc: float = 0.0
    qt: float = 0.0      # decoded but not consumed
    qa: float = 0.0
    qb: float = 0.0
    qc: float = 0.0

def chint_decode(raw: ChintRaw) -> dict:
    """Verified parser arithmetic 0x8D998 (V120):
    group 1 (0..3)  *= 0.001*IrAt
    group 2 (4..10) *= 0.1*IrAt*(0.1*UrAt)
    The 4th and 8th values (Pt, Qt) are decoded but not forwarded."""
    cur_scale = 0.001 * raw.ir_at
    pwr_scale = 0.1 * raw.ir_at * (0.1 * raw.ur_at)
    return {
        'slot': raw.slot,
        'ia': cur_scale * raw.ia, 'ib': cur_scale * raw.ib,
        'ic': cur_scale * raw.ic, 'pt': cur_scale * raw.pt,
        'pa': pwr_scale * raw.pa, 'pb': pwr_scale * raw.pb,
        'pc': pwr_scale * raw.pc, 'qt': pwr_scale * raw.qt,
        'qa': pwr_scale * raw.qa, 'qb': pwr_scale * raw.qb,
        'qc': pwr_scale * raw.qc,
    }

def p16_p17_from_slots(slots: list[ChintRaw], A: float = 0.0,
                       variant: str = 'v120') -> dict:
    """Verified 91726/90663 (V120) and 90EF5/8FEFA (V112) summing behaviour.
    Each array has two slots (p1f@15 V120 / p35d@0b V112); p16/p17 fields are
    sums over both slots.
    A = DM pf@06 (V120 0x3C6) / pf@0C (V112 0x3CC), clamped to +/-300 and
    written by 0x940E8 V120 / 0x93825 V112.
    V120: p16@36/38/3A, p17@26/28/2A/2C.
    V112: p16@34/36/38, p17@24/26/28/2A."""
    d = [chint_decode(x) for x in slots]
    ia = sum(x['ia'] for x in d); ib = sum(x['ib'] for x in d); ic = sum(x['ic'] for x in d)
    pa = sum(x['pa'] for x in d); pb = sum(x['pb'] for x in d); pc = sum(x['pc'] for x in d)
    # exact float immediate 0x43961cb0 = 300.22412109375 from 0x940E2/0x9381F
    A = clamp(A, -300.22412109375, 300.22412109375)
    if variant == 'v112':
        return {
            'p16_34': ia, 'p16_36': ib, 'p16_38': ic,
            'p17_24': pa + A / 3.0,
            'p17_26': pb + A / 3.0,
            'p17_28': pc + A / 3.0,
            'p17_2a': pa + pb + pc + A,
        }
    return {
        'p16_36': ia, 'p16_38': ib, 'p16_3a': ic,
        'p17_26': pa + A / 3.0,
        'p17_28': pb + A / 3.0,
        'p17_2a': pc + A / 3.0,
        'p17_2c': pa + pb + pc + A,
    }

def p3b6_p3b7_p45a_from_sequence(p17_seq: list[dict],
                                 variant: str = 'v120') -> dict:
    """Model accumulation/average + 0x4D03 mode 2.
    V120: 8BABC -> p3b6@1A/1C/1E from p17@26/28/2A; 8D0DE -> p3b7@2A/2C/2E;
          builder 8BE7A -> packet words 0x1D..0x1F.
    V112: 8BA63 -> p3b6@14/16/18 from p17@24/26/28; 8CBF7 ->
          p3b7@1E/20/22; helper 8C5A8 -> packet words 0x1D..0x1F.
    Both end as DS p45A@34/36/38 = 10*i16(0.1*p3b7 phase).
    Average resets every 500 calls."""
    if variant == 'v112':
        acc_map = {'14': 'p17_24', '16': 'p17_26', '18': 'p17_28'}
        avg_map = {'1e': '14', '20': '16', '22': '18'}
    else:
        acc_map = {'1a': 'p17_26', '1c': 'p17_28', '1e': 'p17_2a'}
        avg_map = {'2a': '1a', '2c': '1c', '2e': '1e'}
    acc = {o: 0.0 for o in acc_map}
    avgs = None; count = 0; first_out = None
    out_hist = []
    for rec in p17_seq:
        for o, src in acc_map.items():
            acc[o] += rec[src]
        count += 1
        if count >= 500:
            avgs = {f'p3b7_{o}': acc[src] / count for o, src in avg_map.items()}
            avgs['count'] = count
            phase_avgs = list(avgs[f'p3b7_{o}'] for o in avg_map)
            out = dict(avgs)
            out.update({
                # DM builder scaling: i16(0.1*p3b7) (truncating model),
                # DS parser 0x88C70/0x88C87: p45A@34/36/38 = 10*i16(word)
                'p45a_34': 10.0 * int(0.1 * phase_avgs[0]),
                'p45a_36': 10.0 * int(0.1 * phase_avgs[1]),
                'p45a_38': 10.0 * int(0.1 * phase_avgs[2]),
            })
            out_hist.append(out)
            if first_out is None: first_out = out
            acc = {o: 0.0 for o in acc_map}
            count = 0
    return {'last_average': avgs, 'first_packet': first_out,
            'packets': out_hist, 'samples': len(p17_seq),
            'variant': variant}

def v112_residual_to_dm_p1c26(residual_3b7_26: float,
                              p3de36_bit3: bool = False) -> dict:
    """V112 DS builder 8B026 / DM parser 8B06E (word 0x14 -> p1C@26).
    Word 0x14 is 0 if p3DE@36 bit3 set; 0xFFFF if -10 < r < 0; else
    i16(0.1*r).  DM p1C@26 = 10*i16(word), so the sentinel becomes -10 W."""
    if p3de36_bit3:
        word = 0
    elif -10.0 < residual_3b7_26 < 0.0:
        word = -1                  # 0xFFFF signed
    else:
        word = int(0.1 * residual_3b7_26)
    # i16 wrap for display; realistic residual magnitudes stay in range
    word_i16 = ((word + 0x8000) & 0xFFFF) - 0x8000
    return {'word_0x14': word_i16, 'p1c_26_w': 10.0 * word_i16}

def clamp(x, lo, hi):
    """Scalar clamp used by both models; defined early for helpers."""
    return max(lo, min(hi, x))

# ---------------- DS per-channel helper sums 0x8EBF7/8F9F0 (V120) ----------------
@dataclass
class ChannelState:
    ef46: float = 0.0
    state: int = 0       # 0xF440+64*i @0x3F
    substate: int = 0    # 0xF440+64*i @0x3E

def bd_helpers(channels: list[ChannelState]) -> dict:
    """ThreeBD@16 = 8EBF7 (V120) / 8E8BA (V112): sum of ef46 over
    state in {1,2}, or state==5 and substate==1, including only ef46>0.
    ThreeBD@18 = 8F9F0 / 8F704: sum over state in {3,4}, or state==5 and
    substate==2, with no sign filter.  Structs at 0xF440 (V120) /
    0xF400 (V112), four channels."""
    b16 = 0.0; b18 = 0.0
    for ch in channels:
        include16 = (ch.state in (1, 2) or (ch.state == 5 and ch.substate == 1))
        if include16 and ch.ef46 > 0.0:
            b16 += ch.ef46
        include18 = (ch.state in (3, 4) or (ch.state == 5 and ch.substate == 2))
        if include18:
            b18 += ch.ef46
    return {'p3bd_16': b16, 'p3bd_18': b18}

# ---------------- handlers ----------------
@dataclass
class State:
    # common meaningful state
    gdes: float = 0.0
    # Verified reset 0x89CB3/0x89BC8 writes 0x46ABE000/0xC6ABE000 = +/-22000,
    # not +/-88000 (handler clamp remains +/-88000 at 0x47ABE000/0xC7ABE000).
    u: float = 22000.0      # 3C6@02 reset +22000
    l: float = -22000.0     # 3C6@04 reset -22000
    p4: float = 0.0         # 3C6@06
    p5: float = 0.0         # 3C6@08
    f26: int = 0            # 3C6@26
    # V120 targets/filters (unused in V112 mapping)
    t_up: float = 0.0       # V120 3C2@36 / V112 3C2@32
    t_lo: float = 0.0       # V120 3C2@18 / V112 3C2@2e
    prev16: float = 0.0     # V120 3C2@16
    prev1c: float = 0.0     # V120 3C2@1c
    f30: float = 0.0        # V120 3C2@30
    f32: float = 0.0        # V120 3C2@32
    f2c: float = 0.0        # V112 3C2@2c
    c07: int = 0; c0d: int = 0       # V120 hysteresis counters
    c08: int = 0; c0a: int = 0; c0c: int = 0  # V120 dwell counters
    c09: int = 0            # V120 update divider @09 / V112 Z-dwell middle @09
    c0b: int = 0            # V112 update divider @0b
    c05: int = 0; c06: int = 0       # V112 hysteresis counters (A=@05/F26=1, B=@06/F26=0)
    c0c_v112: int = 0       # V112 dwell alt @0c
    flags2e: int = 0; flags2f: int = 0 # V120 final 3B7@2E/2F
    flags28: int = 0; flags29: int = 0 # V112 final 3B7@28/29
    z: float = 0.0          # V120 Z=3C2@28 / V112 Z=3C2@26
    q: float = 0.0          # V120 Q=3C2@34 / V112 sum target=3C2@28
    r24: float = 0.0        # V120 R24=3C2@24 / V112 R20=3C2@20
    a3c: float = 0.0        # V120 A=3C2@3c / V112 A24=3C2@24
    r1e: float = 0.0        # V120 R1e=3C2@1e / V112 F14=3C2@14
    c4_24: float = 0.0      # V120 3C4@24 LPF output
    c4_26: float = 0.0      # V120 3C4@26 packet/accounting; V112 3C4@1c
    scale_3e: float = 0.0   # V120 3E6@08 / V112 3E5@08 (named from code; scale source)
    # helper bound states
    b_up: float = 0.0       # V120 3C2@12 / V112 3C2@0e
    b_lo: float = 0.0       # V120 3C2@2c / V112 3C2@12
    factor: float = 0.0     # V120 3C2@20 / V112 3C2@16 (RAM zero; gate forces 1)
    flag38: int = 0         # V120 3C2@38 / V112 3C2@2a (NOT 3DF@38)
    flag3e9: int = 0        # V120 3E9@38 / V112 3E8@38
    status3df38: int = 0    # V120 3DF@38 status byte (handler bit3)
    # Verified per-channel helper arrays (F146/F14E, 4 entries each).
    f146: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    f14e: list = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    # Allocator 3C2@3A state and 3CF@26/@28 (V120) / 3CE@26/@28 (V112).
    offset_3c2_3a: float = 0.0
    charge_limit_cf26: float = 0.0
    discharge_limit_cf28: float = 0.0
    bit3c5_6: int = 0       # selects 5 vs 50 divider V120
    bit3cd_3c_2: int = 0    # V120 r0=max(P4,F32) when set
    bit3df37_15: int = 0    # V120/V112 scale source select
    packet24: float = 0.0   # V120 3C4@24 filter
    packet26: float = 0.0   # V120 3C4@26 helper alt input / V112 not used
    packet28: float = 0.0   # V120 3C4@28 Q term / V112 3C4@20
    packet2a: float = 0.0   # V120 3C4@2a F30 term
    c4_24_state: float = 0.0
    # outputs / diagnostic
    helper_out: float = 0.0
    final_arg: float = 0.0

@dataclass
class RegInput:
    x: float = 0.0   # 3B7@00
    y: float = 0.0   # 3B7@02
    z: float = 0.0   # 3B7@06
    w: float = 0.0   # 3B7@08
    b: float = 0.0   # 3BD@16
    c: float = 0.0   # 3BD@18
    en: int = 1      # 3C4@20 V120 / 3C4@18 V112
    count: int = 1   # 3C4@22 V120 / 3C4@1a V112
    f15a_fallback: int = 0  # 3C5@1a/@1b nonzero

def handler_v120(s: State, bup, blo, gdes, p4=0.0, p5=0.0, flag=1, f15a_nonzero=False):
    bup = clamp(float(bup), -88000.0, 88000.0)
    blo = clamp(float(blo), -88000.0, 88000.0)
    s.p4 = clamp(float(p4), 0.0, 88000.0)
    s.p5 = float(p5)
    if flag == 1:
        s.gdes = float(gdes)
        s.t_up = bup; s.t_lo = blo
        # Handler writes 3DF@38 bit3 (|Gdes + 0x3C2@14| > 9), NOT helper
        # gate byte 3C2@38 (which is driven by 0x9037C/0x9006B status logic).
        s.status3df38 = (s.status3df38 & ~0x8) | (0x8 if abs(s.gdes) > 9.0 else 0)
    elif flag == 0:
        s.gdes = 0.0
        # status bit3 refresh from 3DF@39 bit2 (0x8C625..8C62D)
        s.status3df38 = s.status3df38 & ~0x8
        if f15a_nonzero:
            # static firmware shows both targets use r1 (Blo) because r0 was zeroed at 0x8c61e
            s.t_lo = max(blo, s.prev1c)
            s.t_up = max(blo, s.prev16)
        else:
            s.t_lo = s.prev1c
            s.t_up = s.prev16
    else:
        pass  # P4/P5 stored; no Gdes/target update
    return s

def handler_v112(s: State, bup, blo, gdes, p4=0.0, p5=0.0, flag=1, f15a_nonzero=False):
    bup = clamp(float(bup), -88000.0, 88000.0)
    blo = clamp(float(blo), -88000.0, 88000.0)
    s.gdes = float(gdes)  # always stored before branch
    s.p4 = clamp(float(p4), 0.0, 88000.0)
    s.p5 = float(p5)
    if flag == 1 or (flag == 0 and f15a_nonzero):
        s.t_up = bup; s.t_lo = blo
    return s

def f146_individual_contributions(scale_3c5_04: float, ef00: list[float]) -> dict:
    """Per-channel F146 contributions from the verified population loop.

    F146[i] = max(3C5@04 * EF00[i], 0.001).  The returned list preserves the
    four channel slots; a non-positive EF00 entry becomes the 0.001 floor.
    Units/physical identity of EF00[i] and 3C5@04 remain unproven; no arbitrary
    calibration is applied here.
    """
    vals = (list(ef00) + [0.0] * 4)[:4]
    contrib = [max(float(scale_3c5_04) * float(v), 0.001) for v in vals]
    return {
        'scale_3c5_04': float(scale_3c5_04),
        'ef00': vals,
        'f146': contrib,
        'total': sum(contrib),
        'floor_indices': [i for i, v in enumerate(vals)
                          if max(float(scale_3c5_04) * float(v), 0.001) == 0.001],
    }


def array_path_contributions(f146: list[float], f15e, bit7: int,
                             l_ramp: float, arg: float,
                             f14e: list[float] | None = None) -> dict:
    """Exact per-slot contributions in helper array path (0x8AF8C/0x8AF50).

    Selection prerequisite (checked by caller): bit7 != 0 or F15E[0]/[1]
    nonzero.  F14E[0..1] are rewritten only when L<=0.9 using max(arg -
    F146[1-r], 0); when L>0.9 all four F14E are written with L.  Summation adds
    F146[r] when bit7 or F15E[r] is nonzero; otherwise F14E[r] is added only
    for r in {0,1}; r=2/3 are skipped unless bit7/F15E[r] selects them.
    """
    f15e4 = (list(f15e) + [0, 0, 0, 0])[:4]
    f146_4 = (list(f146) + [0.0] * 4)[:4]
    old_f14e = (list(f14e) if f14e is not None else [0.0] * 4)
    old_f14e = (old_f14e + [0.0] * 4)[:4]
    if l_ramp > 0.9:
        updated = [float(l_ramp)] * 4
    else:
        updated = list(old_f14e)
        for r in (0, 1):
            updated[r] = max(float(arg) - f146_4[1 - r], 0.0)
    contributions = []
    for r in range(4):
        if bit7 or f15e4[r]:
            contributions.append(f146_4[r])
        elif (r & 0xFFFE) == 0:
            contributions.append(updated[r])
        else:
            contributions.append(0.0)
    return {
        'path_selected': bool(bit7 or f15e4[0] or f15e4[1]),
        'updated_f14e': updated,
        'contributions_by_index': contributions,
        'sources': [('F146' if (bit7 or f15e4[r]) else
                     ('F14E' if (r & 0xFFFE) == 0 else 'skipped'))
                    for r in range(4)],
        'total_lower': sum(contributions),
    }


def reciprocal_channel_reference(f248: float, f2d6: float,
                                 ef00: float) -> float:
    """Verified reciprocal reference form F45A/F41A = F248*F2D6/max(EF00,1)."""
    return float(f248) * float(f2d6) / max(float(ef00), 1.0)


def channel_state_transition_scenarios() -> None:
    print('== BATTERY CONVERTER CHANNEL STATE / ALTERNATIVE PATH MODEL ==')
    print('All values are synthetic scenarios; no runtime hidden state is measured.')
    print('\n-- F146 individual contributions from 3C5@04 and EF00[0..3] --')
    for scale, ef00 in [(1.0, [10.0, 5.0, 0.0, -5.0]),
                        (2.0, [10.0, 5.0, 0.0, 3.0]),
                        (0.25, [12.5, 12.5, 12.5, 12.5]),
                        (1.0, [12.5, 0.0, 0.0, 0.0])]:
        r = f146_individual_contributions(scale, ef00)
        print(f'  scale={scale:>5.2f} EF00={ef00} -> F146={[round(x,3) for x in r["f146"]]} '
              f'total={r["total"]:.3f} floor_idx={r["floor_indices"]}')
    print('\n-- F15E / bit7 / F14E per-slot contributions (F146=[12.5,7.5,5,2.5]) --')
    f146 = [12.5, 7.5, 5.0, 2.5]
    scenarios = [
        ('bit7=1, L=50, arg=0', dict(bit7=1, f15e=[0, 0, 0, 0], l_ramp=50, arg=0)),
        ('F15E=[1,0,0,0], L=50, arg=0', dict(bit7=0, f15e=[1, 0, 0, 0], l_ramp=50, arg=0)),
        ('F15E=[1,1,0,0], L=50, arg=0', dict(bit7=0, f15e=[1, 1, 0, 0], l_ramp=50, arg=0)),
        ('F15E=[1,1,1,1], L=50, arg=0', dict(bit7=0, f15e=[1, 1, 1, 1], l_ramp=50, arg=0)),
        ('F15E=[0,0,1,0] (not path)', dict(bit7=0, f15e=[0, 0, 1, 0], l_ramp=50, arg=0)),
        ('F15E=[1,0,1,0], L=0.5, arg=20', dict(bit7=0, f15e=[1, 0, 1, 0], l_ramp=0.5, arg=20, f14e=[1, 2, 3, 4])),
        ('F15E=[1,0,0,1], L=0.5, arg=20', dict(bit7=0, f15e=[1, 0, 0, 1], l_ramp=0.5, arg=20, f14e=[1, 2, 3, 4])),
    ]
    for name, kw in scenarios:
        r = array_path_contributions(f146, kw['f15e'], kw['bit7'], kw['l_ramp'], kw['arg'], kw.get('f14e'))
        print(f'  {name:<35} selected={r["path_selected"]} '
              f'contrib={[round(x,2) for x in r["contributions_by_index"]]} '
              f'sources={r["sources"]} total={r["total_lower"]:.2f} '
              f'F14E={[round(x,2) for x in r["updated_f14e"]]}')
    print('\n-- Synthetic pre/post alternative-path switch (F146=[2.5]*4) --')
    for variant in ('v120', 'v112'):
        s = State(f146=[2.5] * 4)
        h = handler_v120 if variant == 'v120' else handler_v112
        step = reg_v120 if variant == 'v120' else reg_v112
        h(s, 400, 50, 0)
        for _ in range(1200):
            step(s, RegInput(), {'bit3c5_7': 1})
        pre50 = s.final_arg
        h(s, 400, 100, 0)
        for _ in range(1200):
            step(s, RegInput(), {'bit3c5_7': 1})
        pre100 = s.final_arg
        # Synthetic switch example: clear bit7 path at high request, then
        # default U/L tracks Blo 100 and later 50.
        h(s, 400, 100, 0)
        for _ in range(1200):
            step(s, RegInput(), {})
        post100 = s.final_arg
        h(s, 400, 50, 0)
        for _ in range(1200):
            step(s, RegInput(), {})
        post50 = s.final_arg
        print(f'  {variant}: bit7 pre Blo50={pre50:.2f} Blo100={pre100:.2f} | '
              f'default post Blo100={post100:.2f} Blo50={post50:.2f}')
    print('\n-- EF00 scaling and reciprocal reference examples --')
    for f248, f2d6, ef00 in [(100.0, 0.5, [0.0, 5.0, 10.0]),
                             (50.0, 1.0, [12.5, 12.5])]:
        vals = [reciprocal_channel_reference(f248, f2d6, e) for e in ef00]
        print(f'  F248={f248} F2D6={f2d6} EF00={ef00} -> reference={[round(x,3) for x in vals]}')
    print('\n-- Downstream channel eligibility and allocator pair --')
    for states in ([4, 4, 4, 4], [4, 0, 0, 0], [3, 3, 0, 0]):
        c = channel_allocation_counterfactual(50.0, states, allocation_count=4)
        print(f'  states={states} active={c["active_channel_indices"]} '
              f'share={c["per_channel_share"]:.2f} structural_delivered={c["structural_delivered_estimate"]:.2f}')
    for arg in (-50.0, -10.0, 50.0):
        s = State()
        lim = allocator_limits(s, 'v120', arg, {'b3b9_1e': -20})
        print(f'  final_arg={arg:>6.1f} offset=0 -> V120 charge_limit={lim["charge_limit"]:.2f} '
              f'discharge_limit={lim["discharge_limit"]:.2f}')


# ---------------- helper bound filters (0x8AF8C / 0x8AF50) ----------------
def helper_bounds(s: State, inp: float, variant: str, inp_fb: RegInput, flags: dict):
    """Verified V120 0x8AF8C / V112 0x8AF50 bound helper.

    Verified source order/thresholds:
      bit9 3C5@22 -> upper=lower=+22000 (0x46ABE000)
      else bit7 or F15E[0] or F15E[1] nonzero -> per-channel F146/F14E path
      else F26 != 0 -> upper=lower=0
      else 3C2@38==0 or 3E9/3E8@38!=0 or L>0.9 -> upper=U, lower=L
      else upper=+3E6/3E5@08, lower=-3E6/3E5@08
    The per-channel loop updates F14E[0..1] only when L<=0.9 (0 and 1
    alternate index 1-r in F146); when L>0.9 all four F14E entries are
    written with L.  Summation includes F146[r] when bit7 or F15E[r] is
    nonzero, otherwise F14E[r] only for r in {0,1}; entries 2/3 are skipped
    when bit7=0 and their F15E entry is zero.  Array total is capped at 22000.
    """
    bit7 = int(flags.get('bit3c5_7', 0))
    bit9 = int(flags.get('bit3c5_9', 0))
    f15e = flags.get('f15e', flags.get('f15e_nonzero', [0, 0, 0, 0]))
    if isinstance(f15e, int):
        f15e = [f15e, 0, 0, 0]
    f15e = (list(f15e) + [0, 0, 0, 0])[:4]
    if bit9:
        up = lo = 22000.0
    elif bit7 or f15e[0] or f15e[1]:
        arr = array_path_contributions(s.f146, f15e, bit7, s.l, inp, s.f14e)
        s.f14e = arr['updated_f14e']
        up = 22000.0
        lo = min(arr['total_lower'], 22000.0)
    elif s.f26 != 0:
        up = lo = 0.0
    elif s.flag38 == 0 or s.flag3e9 != 0 or s.l > 0.9:
        up = s.u; lo = s.l
    else:
        up = s.scale_3e; lo = -s.scale_3e
    s.b_up = s.b_up + 0.7 * (up - s.b_up)
    s.b_lo = s.b_lo + 0.7 * (lo - s.b_lo)
    if inp > s.b_up: out = s.b_up
    else: out = max(inp, s.b_lo)
    s.helper_out = out
    return out

def factor_update(s: State, val: float, inp: RegInput, flags: dict, variant: str):
    # Exact core of 0x8C6FE (V120) / 0x8C3DC (V112), 0.002 per pass +/- clamp [0,1].
    bit7 = flags.get('bit3c5_7', 0); bit9 = flags.get('bit3c5_9', 0)
    if s.flag38 == 0 or bit7 or bit9 or s.flag3e9 != 0:
        s.factor = 1.0
        return val
    tmp = val
    if not (inp.b > abs(inp.y - inp.x)) and not (s.l > 0.9):
        tmp = -inp.b if inp.b <= 100.0 else -100.0
    if (inp.b >= 300.0 or s.l >= 0.9 or inp.x >= -0.01 or inp.x <= -100.0):
        s.factor = clamp(s.factor + 0.002, 0.0, 1.0)
    else:
        s.factor = clamp(s.factor - 0.002, 0.0, 1.0)
    return s.factor * tmp

def reg_v120(s: State, inp: RegInput, flags: dict | None = None):
    flags = flags or {}
    # Optional wiring for offline flag scenarios (handler/status writes are
    # separate; these aliases keep synthetic scenarios explicit).
    if 'flag38' in flags: s.flag38 = int(flags['flag38'])
    if 'flag3e9' in flags: s.flag3e9 = int(flags['flag3e9'])
    if '3e9_38' in flags: s.flag3e9 = int(flags['3e9_38'])
    if '3e8_38' in flags: s.flag3e9 = int(flags['3e8_38'])
    if 'scale' in flags and s.scale_3e == 0.0: s.scale_3e = float(flags['scale'])
    # ramps
    s.u = s.u + 0.7 * (s.t_up - s.u)
    s.l = s.l + 0.7 * (s.t_lo - s.l)
    # filters 0.05
    s.f30 = s.f30 + 0.05 * ((inp.y - s.packet2a - inp.c) - s.f30)
    s.f32 = s.f32 + 0.05 * ((inp.w - max(0.0, inp.z + inp.x - inp.y)) - s.f32)
    r0 = max(s.p4, s.f32) if flags.get('bit3cd_3c_2') else s.p4
    r1 = s.f30
    if inp.en == 1:
        # exact branch structure 0x87c20-0x87c5c
        goA = goB = False
        if r1 < 0.0:
            if r1 > s.p5 + 200.0:
                goA = True
            else:
                # fall to L2e
                if r1 >= r0 - 200.0:
                    pass  # L38
                elif r1 > 0.0:
                    goA = True
                if not goA:
                    # L38
                    if r1 > r0:
                        goB = True
                    elif r1 >= s.p5:
                        pass
                    else:
                        goB = True
        else:
            # L2e
            if r1 >= r0 - 200.0:
                pass
            elif r1 > 0.0:
                goA = True
            if not goA:
                if r1 > r0:
                    goB = True
                elif r1 >= s.p5:
                    pass
                else:
                    goB = True
        if goA:
            s.c07 += 1; s.c0d = 0
            if s.c07 > 500:
                s.c07 = 500; s.f26 = 1
        elif goB:
            s.c0d += 1; s.c07 = 0
            if s.c0d > 500:
                s.c0d = 500; s.f26 = 0
    # target Z=3C2@28 selection
    if r1 > 0 and r0 > 100.0:
        s.c0c += 1; s.c08 = 0; s.c0a = 0
        if s.c0c > 600:
            s.c0c = 600; s.z = min(s.gdes, -r0)
    elif r1 < 0 and s.p5 < -100.0:
        s.c0a += 1; s.c08 = 0; s.c0c = 0
        if s.c0a > 600:
            s.c0a = 600; s.z = max(s.gdes, -s.p5)
    else:
        s.c08 += 1; s.c0a = 0; s.c0c = 0
        if s.c08 > 600:
            s.c08 = 600
            if inp.count > 1 and flags.get('3df36_bit4'):
                # H not given explicitly; use inp.c? This branch reads 3C2@14 (model H)
                H = flags.get('H', 0.0)
                s.z = max(s.gdes + H, H + flags.get('3b7_04', 0.0))
            else:
                H = flags.get('H', 0.0)
                s.z = s.gdes + H
    # update Q every 5/50
    period = 50 if flags.get('bit3c5_6') else 5
    s.c09 += 1
    if s.c09 >= period:
        s.c09 = 0
        s.q = s.z + (inp.y - inp.x) + inp.b + s.packet28
    # slew R24 toward Q +/-445
    if s.r24 < s.q - 445.0: s.r24 += 445.0
    elif s.r24 > s.q + 445.0: s.r24 -= 445.0
    else: s.r24 = s.q
    # scale
    if inp.en == 1 and inp.count > 1:
        if s.bit3df37_15: scale = s.gdes
        else: scale = inp.count * s.scale_3e
    else:
        scale = 0.1 * s.scale_3e
    # A3c
    a_old = s.a3c
    s.a3c = clamp(s.z + inp.y, -scale, scale)
    # base & R1e
    base = s.r24 + inp.x - inp.b - s.packet28
    step = 0.340168 * s.a3c - 0.329598 * a_old
    s.r1e = clamp(s.r1e + step, base - scale, base + scale)
    # 3C4@24 LPF 0.059 from R24+R1e
    s.c4_24_state = s.c4_24_state + 0.059 * ((s.r24 + s.r1e) - s.c4_24_state)
    # helper arg selection
    if inp.count > 1 or inp.en == 0:
        arg = s.packet26
    else:
        arg = s.r24 + s.r1e
    h = helper_bounds(s, arg, 'v120', inp, flags)
    r = factor_update(s, -h, inp, flags, 'v120')
    s.final_arg = r
    # post-allocation flags (0x87dc9-0x87df2)
    if s.flag38 != 0 and not flags.get('bit3c5_7') and not flags.get('bit3c5_9') and s.flag3e9 == 0:
        s.flags2e = 1; s.flags2f = 1
    else:
        if h < 0.0:
            s.flags2e = 0; s.flags2f = 1
        elif inp.b > h:
            s.flags2e = 1; s.flags2f = 1
        else:
            s.flags2e = 1; s.flags2f = 0
    return s

def reg_v112(s: State, inp: RegInput, flags: dict | None = None):
    flags = flags or {}
    if 'flag38' in flags: s.flag38 = int(flags['flag38'])
    if 'flag3e9' in flags: s.flag3e9 = int(flags['flag3e9'])
    if '3e9_38' in flags: s.flag3e9 = int(flags['3e9_38'])
    if '3e8_38' in flags: s.flag3e9 = int(flags['3e8_38'])
    if 'scale' in flags and s.scale_3e == 0.0: s.scale_3e = float(flags['scale'])
    s.u = s.u + 0.7 * (s.t_up - s.u)
    s.l = s.l + 0.7 * (s.t_lo - s.l)
    s.f2c = s.f2c + 0.05 * ((inp.y - inp.c) - s.f2c)
    r1 = s.f2c
    P4, P5 = s.p4, s.p5
    # counters / flag26 (V112 exact branch structure 0x8854e-0x88581)
    goA = goB = False
    if r1 < P4 and r1 > P5 + 200.0:
        goA = True
    elif r1 > P4 or r1 < P5:
        goB = True
    if goA:
        s.c05 += 1; s.c06 = 0
        if s.c05 > 500:
            s.c05 = 500; s.f26 = 1
    elif goB:
        s.c06 += 1; s.c05 = 0
        if s.c06 > 500:
            s.c06 = 500; s.f26 = 0
    # Z=3C2@26 updates (exact 0x88583-0x885d1)
    H = flags.get('H', 0.0)  # V112 3C2@30
    if r1 > 0.0 and P4 > 100.0:
        s.z = min(s.gdes, -P4)
    elif r1 < 0.0 and P5 < -100.0:
        s.c0c_v112 += 1; s.c09 = 0
        if s.c0c_v112 > 600:
            s.c0c_v112 = 600; s.z = max(s.gdes, -P5)
    else:
        s.c09 += 1; s.c0c_v112 = 0
        if s.c09 > 600:
            s.c09 = 600; s.z = s.gdes + H
    # sum target 3C2@28 (updated on the same 5/50 divider, counter 3C2@0b)
    period = 50 if flags.get('bit3c5_6') else 5
    s.c0b += 1
    if s.c0b >= period:
        s.c0b = 0
        s.q = s.z + (inp.y - inp.x) + inp.b + s.packet28  # V112 packet28 maps 3C4@20
    # slew 3C2@20 +/-445
    if s.r24 < s.q - 445.0: s.r24 += 445.0
    elif s.r24 > s.q + 445.0: s.r24 -= 445.0
    else: s.r24 = s.q
    # scale
    if inp.en == 1 and inp.count >= 2:
        scale = s.gdes if s.bit3df37_15 else inp.count * s.scale_3e
    else:
        scale = 0.1 * s.scale_3e
    a_old = s.a3c
    s.a3c = clamp(s.z + inp.y, -scale, scale)
    base = s.r24 - inp.b
    step = 0.340168 * s.a3c - 0.329598 * a_old
    s.r1e = clamp(s.r1e + step, base - scale, base + scale)
    # V112 packet feedback 3C4@1c (only when en==1 and count<=1 else divide) -- diagnostic
    if inp.en == 1:
        if inp.count > 1:
            s.c4_26 = (s.r24 + s.r1e) / max(1, inp.count)
        else:
            s.c4_26 = flags.get('c4_1e', 0.0)
    arg = s.r24 + s.r1e
    h = helper_bounds(s, arg, 'v112', inp, flags)
    # V112 extra 3B7@26 = -(h - b), *1.065 if negative; clamp -200 if F15A
    err = -(h - inp.b)
    if err < 0: err *= 1.065
    if flags.get('f15a_nonzero'):
        err = min(err, -200.0)
    s.packet26 = err  # reuse as 3B7@26 diagnostic
    r = factor_update(s, -h, inp, flags, 'v112')
    s.final_arg = r
    # post-allocation flags (0x886eb-0x88727)
    if s.flag38 != 0 and not flags.get('bit3c5_7') and not flags.get('bit3c5_9') and s.flag3e9 == 0:
        if s.l < 0.9:
            s.packet26 = -1.0
        s.flags28 = 1; s.flags29 = 1
    else:
        if h < 0.0:
            s.flags28 = 0; s.flags29 = 1
        elif inp.b > h:
            s.flags28 = 1; s.flags29 = 1
        else:
            s.flags28 = 1; s.flags29 = 0
    return s

# Commands from preserved 2026-12-19 ARI session bc71b485-ba6f-49b8-9e59-b0819d16f0a2
# (10:03:59 mode 3; schedule writes in order; 10:57:47 restore schedule; 10:57:49 mode 0)
CMD_SEQ = [
    ('mode3', None),
    ('schedule', (0,50,200)),
    ('schedule', (0,15,200)),
    ('schedule', (10,15,200)),
    ('schedule', (10,30,200)),
    ('schedule', (100,30,200)),
    ('schedule', (-53,30,200)),
    ('schedule', (400,30,200)),
    ('schedule', (0,100,200)),
    ('schedule', (0,320,400)),
    ('schedule', (0,240,400)),
    ('schedule', (0,66,400)),
    ('schedule', (0,50,400)),
    ('restore_sched', (0,0,0)),
    ('mode0', None),
]

def run_sequence(variant, passes_per_phase=1000, inp=None, flags=None, flag=1, f15a=False, reset=True):
    s = State()
    inp = inp or RegInput(en=1, count=1)
    flags = flags or {}
    out=[]
    step = reg_v120 if variant=='v120' else reg_v112
    # mode entry carries stored schedule 0/0/0
    handler = handler_v120 if variant=='v120' else handler_v112
    handler(s, 0,0,0,0,0,flag=flag, f15a_nonzero=f15a)
    for k in range(passes_per_phase):
        step(s, inp, flags)
    out.append(('mode3 (0/0/0)', s.gdes, s.t_up, s.t_lo, round(s.u,1), round(s.l,1), round(s.z,1), round(s.r24,1), round(s.r24+s.r1e,1), round(s.factor,3), round(s.b_up,1), round(s.b_lo,1)))
    for name,val in CMD_SEQ[1:]:
        if name=='schedule' and val is not None:
            g,blo,bup=val
            handler(s,bup,blo,g,0,0,flag=flag,f15a_nonzero=f15a)
        elif name=='restore_sched':
            g,blo,bup=val; handler(s,bup,blo,g,0,0,flag=flag,f15a_nonzero=f15a)
        for k in range(passes_per_phase):
            step(s, inp, flags)
        out.append((f'{name} {val if val is not None else ""}', s.gdes, s.t_up, s.t_lo, round(s.u,1), round(s.l,1), round(s.z,1), round(s.r24,1), round(s.r24+s.r1e,1), round(s.factor,3), round(s.b_up,1), round(s.b_lo,1)))
    return out, s

def steady(variant, g, blo, bup, inp, flags=None, passes=1500, flag=1, f15a=False):
    s = State(); flags = flags or {}
    handler = handler_v120 if variant == 'v120' else handler_v112
    step = reg_v120 if variant == 'v120' else reg_v112
    handler(s, 0, 0, 0, 0, 0, flag=flag, f15a_nonzero=f15a)
    for _ in range(100): step(s, inp, flags)
    handler(s, bup, blo, g, 0, 0, flag=flag, f15a_nonzero=f15a)
    for _ in range(passes): step(s, inp, flags)
    return s

def extended_experiments():
    print('== EXTENDED HYPOTHESIS / SENSITIVITY MODEL ==')
    print('All feedback values below are synthetic; no inferred physical calibration.')

    print('\n-- A. Schedule/Blo sweep, zero feedback (V120 final vs V112 final/residual) --')
    for blo in [0, 10, 15, 30, 50, 66, 100, 240, 320, 400]:
        inp = RegInput(en=1, count=1)
        s1 = steady('v120', 0, blo, 400, inp)
        s2 = steady('v112', 0, blo, 400, inp)
        print(f'Blo={blo:>3} | V120 final_arg={s1.final_arg:8.2f} helper={s1.helper_out:7.2f} factor={s1.factor:.3f} | '
              f'V112 final_arg={s2.final_arg:8.2f} helper={s2.helper_out:7.2f} 3B7@26={s2.packet26:8.2f} factor={s2.factor:.3f}')

    print('\n-- B. Same schedule with synthetic nonzero feedback (x=-10,y=5,c=0) --')
    for blo in [0, 15, 50, 100, 320]:
        inp = RegInput(x=-10, y=5, c=0, en=1, count=1)
        s1 = steady('v120', 0, blo, 400, inp)
        s2 = steady('v112', 0, blo, 400, inp)
        print(f'Blo={blo:>3} | V120 final={s1.final_arg:8.2f} H={s1.helper_out:7.2f} | '
              f'V112 final={s2.final_arg:8.2f} H={s2.helper_out:7.2f} 3B7@26={s2.packet26:8.2f}')

    print('\n-- C. Feedback b (3BD@16) sweep, 0/50/400, x=-10,y=5,c=0 --')
    for b in [-50, 0, 10, 25, 50, 100]:
        inp = RegInput(x=-10, y=5, b=b, c=0, en=1, count=1)
        s1 = steady('v120', 0, 50, 400, inp)
        s2 = steady('v112', 0, 50, 400, inp)
        print(f'b={b:>4} | V120 final={s1.final_arg:8.2f} | V112 final={s2.final_arg:8.2f} 3B7@26={s2.packet26:8.2f}')

    print('\n-- D. Feedback c (3BD@18) sweep, 0/50/400, x=-10,y=5,b=50 --')
    for c in [-50, 0, 50, 100]:
        inp = RegInput(x=-10, y=5, b=50, c=c, en=1, count=1)
        s1 = steady('v120', 0, 50, 400, inp)
        s2 = steady('v112', 0, 50, 400, inp)
        print(f'c={c:>4} | V120 final={s1.final_arg:8.2f} f30={s1.f30:7.2f} | '
              f'V112 final={s2.final_arg:8.2f} f2c={s2.f2c:7.2f} 3B7@26={s2.packet26:8.2f}')

    print('\n-- E. Flag-branch sweep, 0/50/400, x=-10,y=5,b=50,c=0 --')
    flag_cases = [
        ('base', {}),
        ('bit3c5_6 (50-pass)', {'bit3c5_6': 1}),
        ('bit3c5_7 helper-alt', {'bit3c5_7': 1}),
        ('bit3c5_9 scale-alt', {'bit3c5_9': 1}),
        ('3df/3e8 status=1', {'3df36_bit4': 1, '3e9_38': 1, '3e8_38': 1}),
        ('F15A nonzero', {'f15a_nonzero': 1}),
        ('count=2', {}),
    ]
    for name, fl in flag_cases:
        cnt = 2 if name == 'count=2' else 1
        inp = RegInput(x=-10, y=5, b=50, c=0, en=1, count=cnt)
        f15a = bool(fl.get('f15a_nonzero'))
        s1 = steady('v120', 0, 50, 400, inp, fl, f15a=f15a)
        s2 = steady('v112', 0, 50, 400, inp, fl, f15a=f15a)
        print(f'{name:<22} | V120 final={s1.final_arg:8.2f} | V112 final={s2.final_arg:8.2f} 3B7@26={s2.packet26:8.2f}')

    print('\n-- F. DS per-channel helper sums (3BD@16/3BD@18) --')
    for state, sub, val in [(0,0,50),(1,0,50),(2,0,50),(3,0,50),(4,0,50),(5,1,50),(5,2,50),(1,0,-50),(3,0,-50)]:
        r = bd_helpers([ChannelState(ef46=val, state=state, substate=sub)])
        print(f'state={state} sub={sub} ef46={val:>4} -> 3BD@16={r["p3bd_16"]:7.1f} 3BD@18={r["p3bd_18"]:7.1f}')
    # V112 residual response to b computed by the helper
    for b in [0, 25, 50, 100]:
        inp = RegInput(x=0, y=0, b=b, c=0, en=1, count=1)
        s2 = steady('v112', 0, 50, 400, inp)
        print(f'V112 with b=3BD@16={b:>3}, H={s2.helper_out:6.1f}: 3B7@26={s2.packet26:8.2f}')

    print('\n-- G. CHINT decode -> p16/p17 -> accumulator -> 0x4D03 mode2 p45A --')
    # IrAt=100, UrAt=100 -> PT factor 0.1*100=10; current scale 0.1 A/raw; power scale 100 W/raw.
    z = ChintRaw(slot=1, ir_at=100, ur_at=100)
    chint_pa = ChintRaw(slot=0, ir_at=100, ur_at=100, ia=10, pa=1.0)
    cases = [
        ('CHINT only (Pa raw 1 -> 100 W, A=0)', [chint_pa, z], 0.0),
        ('internal A=60 only, CHINT zero', [ChintRaw(slot=0, ir_at=100, ur_at=100), z], 60.0),
        ('CHINT Pa=100 W + internal A=60', [chint_pa, z], 60.0),
        ('CHINT Pa=100 W + internal A=300', [chint_pa, z], 300.0),
    ]
    for variant in ('v120', 'v112'):
        print(f'  variant={variant}')
        for name, slots, A in cases:
            d = p16_p17_from_slots(slots, A, variant=variant)
            seq = [d for _ in range(500)]
            pkt = p3b6_p3b7_p45a_from_sequence(seq, variant=variant)['first_packet']
            src = 'p17@26' if variant == 'v120' else 'p17@24'
            avg = 'p3b7@2a' if variant == 'v120' else 'p3b7@1e'
            print(f'    {name:<38} {src}={d["p17_26" if variant == "v120" else "p17_24"]:7.2f} '
                  f'-> {avg}={pkt["p3b7_2a" if variant == "v120" else "p3b7_1e"]:7.2f} '
                  f'-> p45A@34={pkt["p45a_34"]:7.1f}')
    print('Decoded sample (IrAt=100,UrAt=100,raw Ia=10,Pa=1):',
          {k: round(v,3) if isinstance(v,float) else v for k,v in chint_decode(chint_pa).items()})
    print('10 W quantisation examples phase Pa -> p45A@34 (truncating i16 model):')
    for v in [95.0, 99.9, 100.0, 104.9, 105.0, 109.9]:
        r120 = p3b6_p3b7_p45a_from_sequence(
            [{'p17_26': v, 'p17_28': 0.0, 'p17_2a': 0.0}] * 500, 'v120')
        r112 = p3b6_p3b7_p45a_from_sequence(
            [{'p17_24': v, 'p17_26': 0.0, 'p17_28': 0.0}] * 500, 'v112')
        print(f'  {v:6.1f} -> V120 p45A@34={r120["first_packet"]["p45a_34"]:6.1f} '
              f'| V112 p45A@34={r112["first_packet"]["p45a_34"]:6.1f}')
    # Changing CHINT during the 500-sample window shows the average retains a CHINT share.
    seq120 = ([{'p17_26': 100.0, 'p17_28': 0.0, 'p17_2a': 0.0} for _ in range(250)] +
              [{'p17_26': 0.0,   'p17_28': 0.0, 'p17_2a': 0.0} for _ in range(250)])
    seq112 = ([{'p17_24': 100.0, 'p17_26': 0.0, 'p17_28': 0.0} for _ in range(250)] +
              [{'p17_24': 0.0,   'p17_26': 0.0, 'p17_28': 0.0} for _ in range(250)])
    p120 = p3b6_p3b7_p45a_from_sequence(seq120, 'v120')['first_packet']
    p112 = p3b6_p3b7_p45a_from_sequence(seq112, 'v112')['first_packet']
    print(f'250 samples at 100 W CHINT-derived + 250 at 0: V120 p3b7@2a={p120["p3b7_2a"]:.1f} '
          f'p45A@34={p120["p45a_34"]:.1f} | V112 p3b7@1e={p112["p3b7_1e"]:.1f} '
          f'p45A@34={p112["p45a_34"]:.1f}')

    print('\n-- H. V112 residual/limit channel 3B7@26 -> 0x5303 -> DM p1C@26 --')
    for r in [-250.0, -200.0, -50.0, -10.0, -9.9, -1.0, -0.1, 0.0, 0.1, 9.9, 50.0]:
        m = v112_residual_to_dm_p1c26(r)
        print(f'  3B7@26={r:7.1f} W -> 0x5303 word0x14={m["word_0x14"]:5d} '
              f'-> p1C@26={m["p1c_26_w"]:6.1f} W')
    print('  If p3DE@36 bit3 is set: word=0 -> p1C@26=0.0 W for every residual')
    # V112 post-force branch 3B7@26=-1.0 when flag38!=0, count<=1? encoded:
    # 3C2@2A!=0, bits7/9 clear, 3E8@38==0, L<0.9 -> final residual -1.0
    for lval in [0.5, 0.9, 1.0]:
        inp = RegInput(x=-10, y=5, b=50, c=0, en=1, count=1)
        s = steady('v112', 0, 50, 400, inp, flags={'H': 0.0}, passes=50)
        s.l = lval; s.flag38 = 1
        # one direct branch evaluation matching reg_v112 post-code check
        raw = -(s.helper_out - inp.b)
        if raw < 0: raw *= 1.065
        forced = -1.0 if (s.flag38 != 0 and s.l < 0.9) else raw
        print(f'  L={lval:.1f}: pre-post residual={raw:7.2f} W -> post-code={forced:7.2f} W')

    print('\n-- I. Task 6 preserved A/B/C validation targets (synthetic feedback only) --')
    # Targets from labor-sustained-charging-energy-balance.md §9.3 (raw persisted rows,
    # reported register values; not independent energy-balance validation).
    targets = [
        ('A', 'ARI S1 2026-12-19 08:52', 'ari', 'v120', (0, 50, 400), +10.82, -55.16, +7.45),
        ('B', 'ARI L12 2026-12-19 10:14 after Blo=320 trigger', 'ari', 'v120', (0, 50, 400), +50.00, -106.81, -34.90),
        ('C', 'Labor 2026-12-21 20:22-20:26', 'labor', 'v112', (0, 50, 400), +44.33, -12.04, -34.59),
    ]
    print('  Reported targets (battery/PCC-raw/inverter AC W); schedule G/Blo/Bup=0/50/400:')
    for lab, desc, who, native, sched, bat, pcc, inv in targets:
        print(f'  {lab}: {desc} | battery={bat:+.2f} PCC_raw={pcc:+.2f} inverter={inv:+.2f} (native {native})')
    for lab, desc, who, native, sched, bat, pcc, inv in targets:
        g, blo, bup = sched
        print(f'  -- Target {lab} evaluation under zero synthetic feedback --')
        for variant in ('v120', 'v112'):
            s = steady(variant, g, blo, bup, RegInput(en=1, count=1))
            print(f'     {variant}: final_arg={s.final_arg:7.2f} helper={s.helper_out:7.2f} '
                  f'3B7@26={s.packet26:8.2f} factor={s.factor:.3f}')
        # Feasibility under synthetic b, explicitly a sensitivity check, not a fit
        print('     synthetic b sensitivity (x=-10,y=5,c=0; NOT a physical fit):')
        for b in [0, 10, 25, 50, 100]:
            inp = RegInput(x=-10, y=5, b=b, c=0, en=1, count=1)
            s120 = steady('v120', g, blo, bup, inp)
            s112 = steady('v112', g, blo, bup, inp)
            print(f'       b={b:>3}: V120 final={s120.final_arg:7.2f} | '
                  f'V112 final={s112.final_arg:7.2f} residual={s112.packet26:8.2f}')
        # bias/quantisation check using preserved reported PCC raw only as illustrative input
        print('     pf bias/quantisation sensitivity (phase Pa synthetic = |PCC raw|/3):')
        phase = abs(pcc) / 3.0
        for k in [-300.0, -100.0, 0.0, +100.0, +300.0]:
            # no raw CHINT words are preserved here; treat phase as net phase estimate
            # directly in p17 phase slot (clearly labelled illustrative).
            val = phase + k / 3.0
            r120 = p3b6_p3b7_p45a_from_sequence(
                [{'p17_26': val, 'p17_28': val, 'p17_2a': val}] * 500, 'v120')['first_packet']
            r112 = p3b6_p3b7_p45a_from_sequence(
                [{'p17_24': val, 'p17_26': val, 'p17_28': val}] * 500, 'v112')['first_packet']
            print(f'       K={k:+6.1f} W -> phase p17={val:7.2f} W -> p45A@34 '
                  f'V120={r120["p45a_34"]:6.1f} V112={r112["p45a_34"]:6.1f}')

    print('\n-- J. Validation limits/assumptions --')
    print('  * DS pass rate/timing, runtime flags, channel states and 3B7/3BD feedback are not measured.')
    print('  * A/B/C targets are reported register values, not independent metered boundary data.')
    print('  * p45A is a reported feedback path (DM->DS mode2 -> DS reporting), not DS 88507/87BA5 input.')
    print('  * No fitted constants: b sweep and bias values are defined scenario inputs (0..100 W / manual +/-300 W).')


# ---------------- 2026-12-22 active-power feedback builder/parser model ----------------
def i16_trunc(x: float) -> int:
    """Model C28x f32toi16 truncation toward zero (no rounding); wrap is not
    expected in physical ranges but retained as signed 16-bit."""
    v = int(x)
    v = ((v + 0x8000) & 0xFFFF) - 0x8000
    return v

def mode0_packet_words_from_p17(variant: str, p17: dict) -> dict:
    """Verified V120 DM builder 0x8E782 / V112 0x8E958 for 0x4D03 mode 0.
    Input dict keys are the DM page17 float fields and CAN correction sums:
      V120: p17_22 (P1 total + CAN correction), corr_25A_18,
            p17_2c (total corrected P1-P2+CAN+K), p17_2e, p17_30
      V112: p17_20 (P1 total + CAN correction), corr_35F_34,
            p17_2a (total corrected), p17_2c, (0x0E hardcoded 0)
    Packet words are signed i16 bytes; DS parser multiplies words 0x11..0x13
    (and V120 0x0E) by 10 W after reading i16."""
    if variant == 'v112':
        return {
            'word_0e': 0,
            'word_11': i16_trunc(0.1 * (p17.get('p17_20', 0.0) + p17.get('corr_35F_34', 0.0))),
            'word_12': i16_trunc(0.1 * p17.get('p17_2a', 0.0)),
            'word_13': i16_trunc(0.1 * p17.get('p17_2c', 0.0)),
        }
    return {
        'word_0e': i16_trunc(0.1 * p17.get('p17_30', 0.0)),
        'word_11': i16_trunc(0.1 * (p17.get('p17_22', 0.0) + p17.get('corr_25A_18', 0.0))),
        'word_12': i16_trunc(0.1 * p17.get('p17_2c', 0.0)),
        'word_13': i16_trunc(0.1 * p17.get('p17_2e', 0.0)),
    }

def ds_feedback_from_mode0(variant: str, words: dict) -> dict:
    """DS mode-0 parser 0x88B02/0x88B0B maps packet words to 3B7 fields:
      3B7@08 = 10 * word_0e (V112 word_0e is zero),
      3B7@00 = 10 * word_11,
      3B7@02 = 10 * word_12,
      3B7@06 = 10 * word_13.
    (3B7@12 = uint16 word_14; not a 87BA5/88507 input in this model.)"""
    return {
        'three_b7_08': 10.0 * words['word_0e'],
        'three_b7_00': 10.0 * words['word_11'],
        'three_b7_02': 10.0 * words['word_12'],
        'three_b7_06': 10.0 * words['word_13'],
    }

def reginput_from_feedback(fb: dict, b: float = 0.0, c: float = 0.0,
                           en: int = 1, count: int = 1) -> RegInput:
    return RegInput(
        x=fb['three_b7_00'], y=fb['three_b7_02'],
        z=fb['three_b7_06'], w=fb['three_b7_08'],
        b=b, c=c, en=en, count=count,
    )

def active_feedback_experiments():
    print('== ACTIVE-POWER FEEDBACK SIGNAL-FLOW / QUANTISATION MODEL ==')
    print('All p17/p25A/p35F/count/flags inputs below are synthetic. Only field')
    print('provenance, builder/parser arithmetic and equation structure are modelled.')

    print('\n-- K. Synthetic p17 -> 0x4D03 mode0 packet -> DS 3B7 feedback fields --')
    # Explicit V120 and V112 dictionaries avoid field-offset ambiguity.
    p17_v120 = {'p17_22': 73.2, 'corr_25A_18': 4.0, 'p17_2c': -79.4,
                'p17_2e': 16.6, 'p17_30': -19.8}
    p17_v112 = {'p17_20': 73.2, 'corr_35F_34': 4.0, 'p17_2a': -79.4,
                'p17_2c': 16.6}
    for variant, fields in [('v120', p17_v120), ('v112', p17_v112)]:
        w = mode0_packet_words_from_p17(variant, fields)
        fb = ds_feedback_from_mode0(variant, w)
        print(f'  {variant}: p17 inputs={fields}')
        print(f'    packet words (i16): {w}')
        print(f'    DS 3B7@00/02/06/08 (W): '
              f'{fb["three_b7_00"]:.1f}/{fb["three_b7_02"]:.1f}/'
              f'{fb["three_b7_06"]:.1f}/{fb["three_b7_08"]:.1f}')
        print('    (note V112 0x0E is hardcoded 0, so 3B7@08=0)')

    print('\n-- L. 10 W packet truncation boundaries (raw value -> DS 3B7) --')
    for raw in [79.9, 80.0, 89.9, 90.0, -79.9, -80.0, -89.9, -90.0, 0.9, 1.0]:
        word = i16_trunc(0.1 * raw)
        fb = ds_feedback_from_mode0('v120', {'word_0e': word, 'word_11': word,
                                             'word_12': word, 'word_13': word})
        print(f'  raw={raw:+7.1f} W -> word={word:+4d} -> 3B7={fb["three_b7_00"]:+9.1f} W '
              f'(loss={fb["three_b7_00"]-raw:+.1f} W)')

    print('\n-- M. Same schedule 0/10/400 with synthetic feedback before/after 10 W quantisation --')
    print('  (Blo=10 keeps V120 output inside the bound so truncation is visible;')
    print('   at Blo=50 the lower bound hides the difference for these cases.)')
    cases = [
        ('zero-feedback proxy', {'p17_22': 0.0, 'corr_25A_18': 0.0, 'p17_2c': 0.0, 'p17_2e': 0.0, 'p17_30': 0.0},
                                {'p17_20': 0.0, 'corr_35F_34': 0.0, 'p17_2a': 0.0, 'p17_2c': 0.0}),
        ('synthetic modest', {'p17_22': 73.2, 'corr_25A_18': 4.0, 'p17_2c': -79.4, 'p17_2e': 16.6, 'p17_30': -19.8},
                             {'p17_20': 73.2, 'corr_35F_34': 4.0, 'p17_2a': -79.4, 'p17_2c': 16.6}),
        ('synthetic near-boundary', {'p17_22': 99.9, 'corr_25A_18': 0.0, 'p17_2c': 59.9, 'p17_2e': 19.9, 'p17_30': 19.9},
                                    {'p17_20': 99.9, 'corr_35F_34': 0.0, 'p17_2a': 59.9, 'p17_2c': 19.9}),
    ]
    for name, f120, f112 in cases:
        for variant, fields in [('v120', f120), ('v112', f112)]:
            w = mode0_packet_words_from_p17(variant, fields)
            fb = ds_feedback_from_mode0(variant, w)
            inp_q = reginput_from_feedback(fb)
            # unquantized equivalent for contrast (same semantic fields)
            if variant == 'v120':
                raw_x = fields['p17_22'] + fields['corr_25A_18']
                raw_y = fields['p17_2c']; raw_z = fields['p17_2e']; raw_w = fields['p17_30']
            else:
                raw_x = fields['p17_20'] + fields['corr_35F_34']
                raw_y = fields['p17_2a']; raw_z = fields['p17_2c']; raw_w = 0.0
            inp_raw = RegInput(x=raw_x, y=raw_y, z=raw_z, w=raw_w, b=0.0, c=0.0, en=1, count=1)
            s_raw = steady(variant, 0, 10, 400, inp_raw)
            s_q = steady(variant, 0, 10, 400, inp_q)
            print(f'  {name:<25} {variant}: raw 3B7=(x={raw_x:6.1f},y={raw_y:6.1f},z={raw_z:5.1f},w={raw_w:5.1f}) '
                  f'Final={s_raw.final_arg:7.2f}')
            print(f'      quantised 3B7=(x={inp_q.x:6.1f},y={inp_q.y:6.1f},z={inp_q.z:5.1f},w={inp_q.w:5.1f}) '
                  f'Final={s_q.final_arg:7.2f} residual={s_q.packet26:7.2f}')

    print('\n-- N. Hidden channel-state / 3BD@16 effect at 0/50/400 with zero 3B7 --')
    for state, sub, val in [(1,0,25),(1,0,50),(3,0,50),(5,1,25),(5,2,50),(1,0,-50)]:
        h = bd_helpers([ChannelState(ef46=val, state=state, substate=sub)])
        inp = RegInput(b=h['p3bd_16'], c=h['p3bd_18'], en=1, count=1)
        s1 = steady('v120', 0, 50, 400, inp)
        s2 = steady('v112', 0, 50, 400, inp)
        print(f'  state={state}/sub={sub} ef46={val:+4.0f} -> b=3BD@16={h["p3bd_16"]:5.1f}, '
              f'c=3BD@18={h["p3bd_18"]:5.1f} | V120 final={s1.final_arg:7.2f} '
              f'| V112 final={s2.final_arg:7.2f} 3B7@26={s2.packet26:8.2f}')

    print('\n-- O. Separation of CHINT+p45A reported PCC path from DS regulation inputs --')
    chint = ChintRaw(slot=0, ir_at=100, ur_at=100, pa=1.0)
    zslot = ChintRaw(slot=1, ir_at=100, ur_at=100)
    p17 = p16_p17_from_slots([chint, zslot], 0.0, variant='v120')
    pkt = p3b6_p3b7_p45a_from_sequence([p17] * 500, variant='v120')['first_packet']
    print(f'  synthetic CHINT Pa=100 W, K=0 -> p17@26={p17["p17_26"]:.1f} W -> '
          f'p3b7@2a={pkt["p3b7_2a"]:.1f} -> p45A@34={pkt["p45a_34"]:.1f} W')
    for b in [0.0, 50.0]:
        inp = RegInput(x=0.0, y=0.0, z=0.0, w=0.0, b=b, c=0.0, en=1, count=1)
        s1 = steady('v120', 0, 50, 400, inp)
        s2 = steady('v112', 0, 50, 400, inp)
        print(f'  DS feedback b={b:>4.1f} W while p45A unchanged: V120 final={s1.final_arg:7.2f}; '
              f'V112 final={s2.final_arg:7.2f} 3B7@26={s2.packet26:8.2f}')

    print('\n-- P. Active-feedback model assumptions/limits --')
    print('  * 3B7 builder words and parser scale are static; p17 field formulas are')
    print('    reconstructed from verified disassembly and remain subject to hidden')
    print('    runtime CAN/CLA/CHINT/flags inputs not captured by Modbus telemetry.')
    print('  * 10 W truncation assumes C28x f32toi16 truncation; no fitted constants.')
    print('  * Both callers pass 10*i16(packet[0x23]) as p into the parser')
    print('    (V120 0x88BD3..88BD9, V112 0x88BCA..88BD0); stored as 3C4@2A')
    print('    (V120) / 3C4@22 (V112); physical meaning of the getter remains open.')


# ---------------- verified per-channel arrays and allocators (2026-12-22) ----------------
def populate_f146(scale_3c5_04: float, ef00: list[float]) -> list[float]:
    """Verified V120 0x887C0/V112 0x889D0 array population:
    F146[i] = max(3C5@04 * EF00[i], 0.001)  (0x3A83126F floor).
    F146 is a non-negative per-channel power/limit reference; EF00[0..3] are
    per-channel DS feedback values (physical labels unresolved)."""
    vals = (list(ef00) + [0.0] * 4)[:4]
    return [max(float(scale_3c5_04) * float(v), 0.001) for v in vals]


def allocator_limits(s: State, variant: str, final_arg: float, flags: dict | None = None):
    """Verified V120 0x876AA / V112 0x87BEB charge/discharge limit output.

    Input final_arg is the signed scalar after helper/factor (not a direct
    watt command).  Outputs:
      V120 3CF@26 (negative/charge limit) and 3CF@28 (positive/discharge);
      V112 3CE@26/3CE@28; offset state 3C2@3A (V120) / 3C2@22 (V112).
    Special branch sets +/-22000 and clears offset when:
      3B7@1E != 0 (V112 3B7@16), or 3DF/3DE@36/37 bits 5/6 set, or
      mode 3DF@33/3DE@34 == 1.
    Otherwise offset updates by 5 per pass (>=0, <=22000) from comparison of
      3B9@1E with (3B7@2C - 10) for V120 (V112 3B7@24).
    If final_arg > 0: @28=min(final_arg,22000), @26=-440-offset.
    If final_arg <=0: @28=+440, @26=max(final_arg-offset,-22000).
    """
    flags = flags or {}
    r4 = float(final_arg)
    if variant == 'v112':
        b1e_key = ('3b7_16', 'b3b7_1e')
        b2c_key = ('3b7_24', 'b3b7_2c')
        m33_key = ('3de34', '3df33')
        blk5_key = ('3de37_b5', '3df36_b5')
        blk6_key = ('3de37_b6', '3df36_b6')
    else:
        b1e_key = ('3b7_1e', 'b3b7_1e')
        b2c_key = ('3b7_2c', 'b3b7_2c')
        m33_key = ('3df33',)
        blk5_key = ('3df36_b5',)
        blk6_key = ('3df36_b6',)
    def fg(keys, default=0.0):
        for k in keys:
            if k in flags:
                return flags[k]
        return default
    special = (fg(b1e_key, 0.0) != 0.0 or bool(fg(blk5_key, 0)) or
               bool(fg(blk6_key, 0)) or fg(m33_key, 0.0) == 1.0)
    if special:
        s.offset_3c2_3a = 0.0
        s.charge_limit_cf26 = -22000.0
        s.discharge_limit_cf28 = 22000.0
    else:
        b9 = float(fg(('b3b9_1e', '3b9_1e'), 0.0))
        b2c = float(fg(b2c_key, 0.0))
        if b9 > b2c - 10.0:
            s.offset_3c2_3a = clamp(s.offset_3c2_3a + 5.0, 0.0, 22000.0)
        elif s.offset_3c2_3a > 5.0:
            s.offset_3c2_3a = clamp(s.offset_3c2_3a - 5.0, 0.0, 22000.0)
        if r4 > 0.0:
            s.discharge_limit_cf28 = min(r4, 22000.0)
            s.charge_limit_cf26 = -440.0 - s.offset_3c2_3a
        else:
            s.discharge_limit_cf28 = 440.0
            s.charge_limit_cf26 = max(r4 - s.offset_3c2_3a, -22000.0)
    return {'offset': s.offset_3c2_3a,
            'charge_limit': s.charge_limit_cf26,
            'discharge_limit': s.discharge_limit_cf28}


def channel_allocation_counterfactual(total_limit: float, channel_states,
                                      allocation_count: int = 4,
                                      per_channel_factor: float = 1.0) -> dict:
    """Structural counterfactual only: 876AA/87BEB process a channel body only
    when state byte (F47F/F43F stride 0x40) is 3 or 4; 888F9/88731 use
    3C5@17 (uint16 count) and per-channel factors F2D6/F108 / F296/F1C8.
    Equal split over allocation_count is stated as a scenario assumption, not
    a claimed proven converter-sharing equation."""
    states = (list(channel_states) + [0] * 4)[:4]
    active = [i for i, st in enumerate(states) if st in (3, 4)]
    count = max(1, int(allocation_count))
    share = float(total_limit) / count
    delivered = sum(share * float(per_channel_factor) for _ in active)
    return {'active_channel_indices': active,
            'active_count': len(active),
            'allocation_count': count,
            'per_channel_share': share,
            'per_channel_factor': float(per_channel_factor),
            'structural_delivered_estimate': delivered}


def passive_minimum_experiments():
    print('== PASSIVE MINIMUM: VERIFIED HELPER / ARRAY / ALLOCATOR MODEL ==')
    print('All feedback/array/flag inputs below are explicit scenarios, not')
    print('measured runtime internal values; no fitted physical constants.')
    print('Reset U/L = +/-22000; handler clamp +/-88000; schedule targets 0/50/400.')

    print('\n-- Q. Verified steady helper/factor at settled L>0.9 (default flags) --')
    for blo in (50, 100):
        inp = RegInput(en=1, count=1)
        s = steady('v120', 0, blo, 400, inp)
        sv = steady('v112', 0, blo, 400, inp)
        print(f'Blo={blo:>3} | V120 helper={s.helper_out:7.2f} final={s.final_arg:7.2f} factor={s.factor:.3f} '
              f'U={s.u:7.2f} L={s.l:7.2f} | V112 helper={sv.helper_out:7.2f} final={sv.final_arg:7.2f} '
              f'factor={sv.factor:.3f} 3B7@26={sv.packet26:8.2f}')

    print('\n-- R. Helper source gate at steady L>0.9 / L<=0.9 --')
    cases = [
        ('default Blo=50 flag38=0', dict(blo=50, flags={})),
        ('default Blo=50 flag38=1', dict(blo=50, flags={'flag38': 1})),
        ('default Blo=50 flag38=1 3e9=1', dict(blo=50, flags={'flag38': 1, 'flag3e9': 1})),
        ('default Blo=50 f26=1', dict(blo=50, flags={'f26': 1})),
        ('default Blo=50 bit7 array', dict(blo=50, flags={'bit3c5_7': 1})),
        ('default Blo=50 bit9', dict(blo=50, flags={'bit3c5_9': 1})),
        ('default Blo=50 F15E[0]=1', dict(blo=50, flags={'f15e': [1, 0, 0, 0]})),
        ('default Blo=50 F15E=[1,1,0,0]', dict(blo=50, flags={'f15e': [1, 1, 0, 0]})),
        ('default Blo=50 F15E=[1,1,1,1]', dict(blo=50, flags={'f15e': [1, 1, 1, 1]})),
        ('default Blo=50 F15E=[0,0,1,0]', dict(blo=50, flags={'f15e': [0, 0, 1, 0]})),
    ]
    # Explicit per-channel arrays: four equal 12.5 W references.
    f146 = populate_f146(1.0, [12.5, 12.5, 12.5, 12.5])
    for name, kw in cases:
        flags = dict(kw['flags'])
        s = State(f146=list(f146))
        # Direct steady schedule application then settle with explicit state.
        handler_v120(s, 400, kw['blo'], 0, flag=1)
        if 'f26' in flags:
            s.f26 = int(flags['f26'])
        for _ in range(1500):
            reg_v120(s, RegInput(en=1, count=1), flags)
        print(f'{name:<30} | helper={s.helper_out:8.2f} final={s.final_arg:9.2f} '
              f'b_up={s.b_up:8.2f} b_lo={s.b_lo:8.2f} factor={s.factor:.3f}')

    print('\n-- S. Per-channel array path exact gating (F146=[12.5]*4, Blo=50/100) --')
    for blo in (50, 100):
        for label, flags in [
            ('bit7=1', {'bit3c5_7': 1}),
            ('F15E=[1,0,0,0]', {'f15e': [1, 0, 0, 0]}),
            ('F15E=[1,1,0,0]', {'f15e': [1, 1, 0, 0]}),
            ('F15E=[1,1,1,1]', {'f15e': [1, 1, 1, 1]}),
            ('F15E=[0,0,1,0]', {'f15e': [0, 0, 1, 0]}),
        ]:
            s = State(f146=list(f146))
            handler_v120(s, 400, blo, 0, flag=1)
            for _ in range(1500):
                reg_v120(s, RegInput(en=1, count=1), flags)
            print(f'Blo={blo:>3} {label:<17} | helper={s.helper_out:8.2f} '
                  f'final={s.final_arg:9.2f} F14E={[round(x,2) for x in s.f14e]}')

    print('\n-- T. Single active channel array-sum counterfactual (Blo independent) --')
    # 12.5 W = exact equal share of 50 W over 4 channels, no fitted parameter;
    # inactive entries stay at verified 0.001 floor.
    f146_one = populate_f146(1.0, [12.5, 0.0, 0.0, 0.0])
    for blo in (50, 100):
        s = State(f146=list(f146_one))
        handler_v120(s, 400, blo, 0, flag=1)
        for _ in range(1500):
            reg_v120(s, RegInput(en=1, count=1), {'bit3c5_7': 1})
        lim = allocator_limits(s, 'v120', s.final_arg, {'b3b9_1e': 0.0, 'b3b7_2c': 10.0})
        print(f'Blo={blo:>3} bit7=1 F146=[12.5,.001,.001,.001] | helper={s.helper_out:8.3f} '
              f'final={s.final_arg:9.3f} cf26={lim["charge_limit"]:9.3f} cf28={lim["discharge_limit"]:7.1f}')

    print('\n-- U. Allocator 876AA/87BEB limits and channel selection --')
    for final_arg in (-100.0, -50.0, -12.5, 0.0, 25.0):
        s = State()
        lim = allocator_limits(s, 'v120', final_arg, {'b3b9_1e': 0.0, 'b3b7_2c': 10.0})
        sv = State()
        limv = allocator_limits(sv, 'v112', final_arg, {'3b9_1e': 0.0, '3b7_24': 10.0})
        print(f'final_arg={final_arg:7.1f} | V120 3CF@26={lim["charge_limit"]:8.2f} '
              f'3CF@28={lim["discharge_limit"]:7.1f} offset={lim["offset"]:4.1f} | '
              f'V112 3CE@26={limv["charge_limit"]:8.2f} 3CE@28={limv["discharge_limit"]:7.1f}')
    for states in ([4, 4, 4, 4], [3, 0, 0, 0], [4, 0, 0, 0], [0, 0, 0, 0]):
        c = channel_allocation_counterfactual(50.0, states, allocation_count=4)
        print(f'channel states={states} | processed={c["active_channel_indices"]} '
              f'share={c["per_channel_share"]:6.2f} structural_delivered={c["structural_delivered_estimate"]:6.2f}')

    print('\n-- V. Preserved ARI/Labor window targets vs verified branches --')
    targets = [
        ('ARI S1 08:52', 50, 10.815),
        ('ARI S2 09:02', 100, 10.969),
        ('ARI L12 10:14', 50, 50.024),
        ('Labor C 20:22', 50, 44.333),
    ]
    print('Window           Blo  observed_W  default_final  one_channel_share  four_channel_share')
    for name, blo, obs in targets:
        s = steady('v120', 0, blo, 400, RegInput(en=1, count=1))
        print(f'{name:<16} {blo:>4} {obs:10.3f} {s.final_arg:14.2f} {blo/4:18.2f} {blo:18.2f}')
    print('  S1 vs S2: observed mean changes only +0.154 W when Blo 50->100;')
    print('  default helper predicts -50 -> -100.  Active non-default helper array')
    print('  (bit7/F15E) ignores Blo and yields the same output for Blo=50 and 100;')
    print('  JSON premise histograms (raw evidence) are 0/10/20 W bins and do not')
    print('  independently resolve the hidden F146/EF00/channel state.')

    print('\n-- W. Downstream trace beyond final_arg (verified static) --')
    print('  V120 0x876AA (V112 0x87BEB) receives final_arg, calls init')
    print('  0x8B739/0x8B665 and feedback 0x888F9/0x88731, writes 3CF/3CE@26/28.')
    print('  Per-channel loop handles state 3 or 4 only; 89571/891BC updates')
    print('  channel records/counters and reciprocal reference F45A/F41A.')
    print('  V120 0x91A02 consumes 3CF@26/28 as bounds on 3CF@24/@2A; 0x91B0C')
    print('  and related loops compute per-channel current/power references.')
    print('  Battery power telemetry is measured separately and can diverge from')
    print('  final_arg/3CF limits through channel state, per-channel factors/limits,')
    print('  converter dynamics, BMS availability and reporting quantisation.')


# ---------------- 2026-12-22 Self-use phase-active-power / P1/P2 / LOAD model ----------------
def residual_floor_10(x: float) -> float:
    """Verified post-correction minimum-magnitude floor in V120 0x89952
    (0x89b03..0x89b31) and V112 0x8AAC5 (0x8abc2..0x8abfc):
    if |x| < 10, preserve sign but set magnitude to 10; x==0 -> -10."""
    x = float(x)
    if abs(x) >= 10.0:
        return x
    return 10.0 if x > 0.0 else -10.0


def p1_p2_phase_model(variant: str, p1_phases, p2_phases, corrections=None) -> dict:
    """Verified P1/P2 corrected-phase equations.

    p1_phases and p2_phases are window-averaged per-phase CLA products.
    V120 retains signed P2_i; V112 applies absf32 to each window-accumulated
    P2_i before scaling, so P2_i_effective = |P2_i|.  Optional corrections are
    only explicit synthetic terms (e.g. V120 CAN corrections); default zero.
    Aggregates explicitly separate sum(P), sum(abs(P)) and abs(sum(P)).
    """
    p1 = [float(x) for x in p1_phases]
    p2 = [float(x) for x in p2_phases]
    corr = [0.0, 0.0, 0.0] if corrections is None else [float(x) for x in corrections]
    if variant == 'v112':
        p2_eff = [abs(x) for x in p2]
        corrected = [p1[i] - p2_eff[i] for i in range(3)]
    else:
        p2_eff = list(p2)
        corrected = [p1[i] - p2_eff[i] + corr[i] for i in range(3)]
    p1_sum = sum(p1)
    p2_sum = sum(p2)
    return {
        'variant': variant,
        'p1_phases': p1,
        'p2_phases_raw': p2,
        'p2_phases_effective': p2_eff,
        'corrections': corr,
        'corrected_phases': corrected,
        'p1_sum_signed': p1_sum,
        'p1_abs_sum': abs(p1_sum),
        'p1_sum_abs_phases': sum(abs(x) for x in p1),
        'p2_sum_signed': p2_sum,
        'p2_abs_sum': abs(p2_sum),
        'p2_sum_abs_phases': sum(abs(x) for x in p2_eff),
        'corrected_total': sum(corrected),
    }


def headroom_model(variant: str, p1_phases, ceiling_w: float,
                   p1_filtered_signed_total: float | None = None,
                   residuals=None) -> dict:
    """Verified headroom/saturation test in V120 0x89952 / V112 0x8AAC5.

    V120 uses the 0.059-filtered signed P1 total (steady-state sum(P1_i))
    and L=min(p1B@0e, p1C@10); V112 uses abs(raw sum(P1_i)) and
    L=min(p1B@0c, p1C@12).  H=max((L - used_total)/3, 10 W).  Neither uses
    sum(|P1_i|).  max_abs/spread comparisons are the exact non-binding tests
    for the two main V112 ratios; V120 additionally has a negative-direction
    ratio whose detailed branch is intentionally not claimed here.
    """
    p1 = [float(x) for x in p1_phases]
    p1_sum = sum(p1)
    if variant == 'v112':
        used = abs(p1_sum)
    else:
        used = p1_sum if p1_filtered_signed_total is None else float(p1_filtered_signed_total)
    headroom = max((float(ceiling_w) - used) / 3.0, 10.0)
    out = {
        'variant': variant,
        'ceiling_w': float(ceiling_w),
        'p1_total_used_w': used,
        'p1_sum_signed_w': p1_sum,
        'p1_abs_sum_w': abs(p1_sum),
        'p1_sum_abs_phases_w': sum(abs(x) for x in p1),
        'headroom_w': headroom,
    }
    if residuals is not None:
        floored = [residual_floor_10(x) for x in residuals]
        max_abs = max(abs(x) for x in floored)
        spread = max(floored) - min(floored)
        out.update({
            'floored_residuals_w': floored,
            'max_abs_floored_residual_w': max_abs,
            'spread_floored_residual_w': spread,
            'max_abs_nonbinding': max_abs <= headroom,
            'spread_nonbinding': spread <= headroom,
        })
    return out


def _i32_trunc(x: float) -> int:
    v = int(float(x))
    return ((v + 0x80000000) & 0xFFFFFFFF) - 0x80000000


def _trunc_div10(v: int) -> int:
    """C28x/C signed integer division truncates toward zero."""
    if v >= 0:
        return v // 10
    return -((-v) // 10)


def load_eps_phase_word(variant: str, p2_average_w: float,
                        correction_w: float = 0.0, factor: float = 1.0) -> int:
    """Verified frame/register phase-word conversion for LOAD/EPS.

    V120 builder (0x88174/0x882FC..): max(0, p2_average + correction),
    then f32toi16(0.1 * value) truncating toward zero.
    V112 builder (0x87804/later, helper 0x93953): input P2 is per-phase
    abs(window sum); take abs for a cross-variant signed input scenario,
    multiply by max(p35F@1c,1), f32toi32, then ARM parser
    0x24952..0x249c4 divides by 10 with truncation toward zero.
    Both produce a signed 16-bit register raw word; 1 LSB = 10 W.
    """
    if variant == 'v112':
        scaled = abs(float(p2_average_w)) * max(float(factor), 1.0)
        return _trunc_div10(_i32_trunc(scaled))
    value = max(0.0, float(p2_average_w) + float(correction_w))
    return i16_trunc(0.1 * value)


def load_eps_registers(variant: str, p2_average_w, corrections_w=None,
                       factor: float = 1.0) -> dict:
    """Frame-coherent LOAD/EPS phase words and ARM-summed total.

    Note: 0x0504 total is the ARM parser's sum of the three raw phase words
    when all four fields come from the same frame.  L1/L2/L3 and total are
    separate sequential Modbus block reads; a DM refresh between block reads
    can therefore produce transient total != sum(phase) in persisted rows.
    """
    p2 = [float(x) for x in p2_average_w]
    corr = [0.0, 0.0, 0.0] if corrections_w is None else [float(x) for x in corrections_w]
    raw = [load_eps_phase_word(variant, p2[i], corr[i], factor) for i in range(3)]
    return {
        'variant': variant,
        'p2_average_input_w': p2,
        'corrections_w': corr,
        'factor': max(float(factor), 1.0) if variant == 'v112' else float(factor),
        'raw_words': raw,
        'phase_reported_w': [10 * x for x in raw],
        'total_raw_word': sum(raw),
        'total_reported_w': 10 * sum(raw),
    }


def selfuse_mode0_schedule(variant: str, pmax_w: float,
                           config_nibble: int = 0, status_half: int = 0,
                           inv_total_raw: int = 0, pcc_total_raw: int = 0,
                           ext_gen_raw: int = 0, threshold_raw: int = 0) -> dict:
    """Verified ARM mode-0 Self-use schedule record.

    V112 0x159C: record +0 Bup=+Pmax, +4 Blo=-Pmax, +8 Gdes=0.
    V120 0x1574: same default, but if config_nibble==3 and status_half==0:
      t = inv_total(0x0485) - pcc_total(0x0488) + ext_gen(0x04AE) [raw words]
      overflow guard: adds.w t+0x13 with carry -> t=0
      avail = max(0, t - threshold_raw [0x20014228+0x4e])
      record +4 Blo = -min(Pmax, avail) (0 if avail==0)
    Physical identity/scaling of the V120 config/status/threshold fields and
    Pmax helper output are not established; all numeric inputs here are
    explicit synthetic scenario values, not fitted constants.
    """
    pmax = float(pmax_w)
    bup = pmax
    blo = -pmax
    gdes = 0.0
    conditional = (variant == 'v120' and int(config_nibble) == 3
                   and int(status_half) == 0)
    if conditional:
        t = int(inv_total_raw) - int(pcc_total_raw) + int(ext_gen_raw)
        if ((t & 0xFFFFFFFF) + 0x13) > 0xFFFFFFFF:
            t = 0
        avail = max(0, t - int(threshold_raw))
        blo = -min(pmax, float(avail))
    return {
        'variant': variant,
        'pmax_w': pmax,
        'conditional_v120_branch': conditional,
        'record_offsets_semantics': {'+0_Bup': bup, '+4_Blo': blo, '+8_Gdes': gdes},
        'Bup': bup,
        'Blo': blo,
        'Gdes': gdes,
    }


def selfuse_experiments():
    print('== SELF-USE PHASE-ACTIVE-POWER / P1-P2 / LOAD / SHARED-DS MODEL ==')
    print('All numeric inputs below are synthetic scenarios unless explicitly marked')
    print('as reported Labor Phase C phase means; no hidden P2/flags are fitted.')

    print('\n-- S1. ARM mode-0 Self-use schedule records (V112 symmetric vs V120 conditional) --')
    for label, kwargs in [
        ('V112 symmetric Pmax=400', dict(variant='v112', pmax_w=400)),
        ('V120 symmetric default', dict(variant='v120', pmax_w=400)),
        ('V120 cond nibble=3 status=0 inv=6 pcc=2 ext=0 thr=0', dict(
            variant='v120', pmax_w=400, config_nibble=3, status_half=0,
            inv_total_raw=6, pcc_total_raw=2, ext_gen_raw=0, threshold_raw=0)),
        ('V120 cond nibble=3 status=0 inv=0 pcc=2 ext=0 thr=0', dict(
            variant='v120', pmax_w=400, config_nibble=3, status_half=0,
            inv_total_raw=0, pcc_total_raw=2, ext_gen_raw=0, threshold_raw=0)),
        ('V120 cond nibble=3 status=0 inv=700 pcc=0 ext=0 thr=0', dict(
            variant='v120', pmax_w=400, config_nibble=3, status_half=0,
            inv_total_raw=700, pcc_total_raw=0, ext_gen_raw=0, threshold_raw=0)),
        ('V120 cond true threshold=5 inv=6 pcc=0 ext=0', dict(
            variant='v120', pmax_w=400, config_nibble=3, status_half=0,
            inv_total_raw=6, pcc_total_raw=0, ext_gen_raw=0, threshold_raw=5)),
    ]:
        r = selfuse_mode0_schedule(**kwargs)
        print(f"  {label:<55s} -> Bup={r['Bup']:+7.2f} Blo={r['Blo']:+7.2f} Gdes={r['Gdes']:+.2f} cond={r['conditional_v120_branch']}")

    print('\n-- S2. P1/P2 corrected phases: V120 signed P2 vs V112 per-phase abs(P2) --')
    p1 = (25.0, -75.0, -10.0)
    for label, p2 in [('positive P2 (30,20,40)', (30.0, 20.0, 40.0)),
                      ('mixed-sign P2 (30,-20,40)', (30.0, -20.0, 40.0))]:
        print(f'  Input P1={p1} P2={p2}  [{label}]')
        for variant in ('v120', 'v112'):
            r = p1_p2_phase_model(variant, p1, p2)
            print(f"    {variant}: P2_eff={tuple(round(x,2) for x in r['p2_phases_effective'])} "
                  f"corrected_phases={tuple(round(x,2) for x in r['corrected_phases'])} "
                  f"total={r['corrected_total']:7.2f} | P1_sum={r['p1_sum_signed']:7.2f} "
                  f"|P1_sum|={r['p1_abs_sum']:7.2f} sum|P1|={r['p1_sum_abs_phases']:7.2f} "
                  f"sum|P2_eff|={r['p2_sum_abs_phases']:7.2f}")
    print('  Note: no traced aggregate computes sum(|P1_i|); V112 uses |P1 sum| only for headroom')
    print('        and per-phase |P2_i| for corrected phases/total; V120 retains signed sums.')

    print('\n-- S3. V120 filtered-signed vs V112 abs-total headroom (reported Labor Phase C P1 means) --')
    p1_c_means = (25.06024096385542, -74.97991967871486, -9.518072289156626)
    print(f'  Reported Phase C inverter phase means (10 W words): {tuple(round(x,2) for x in p1_c_means)}')
    print('  Ceiling L is NOT observed; tested synthetic ceilings show the conditional difference.')
    print('  ceiling   used120    H120    binds120   used112    H112    binds112   H120-H112')
    for ceil in (0, 100, 200, 400, 1000, 2000, 16000, 40000):
        r120 = headroom_model('v120', p1_c_means, ceil, residuals=p1_c_means)
        r112 = headroom_model('v112', p1_c_means, ceil, residuals=p1_c_means)
        binds120 = r120['max_abs_nonbinding'] is False or r120['spread_nonbinding'] is False
        binds112 = r112['max_abs_nonbinding'] is False or r112['spread_nonbinding'] is False
        print(f"  {ceil:7.0f} {r120['p1_total_used_w']:9.2f} {r120['headroom_w']:8.2f} "
              f"{str(binds120):>10s} {r112['p1_total_used_w']:9.2f} {r112['headroom_w']:8.2f} "
              f"{str(binds112):>10s} {r120['headroom_w']-r112['headroom_w']:10.2f}")
    print('  Threshold for both main residual tests non-binding: '
          'L>=240.68 W (V120), L>=359.56 W (V112); steady difference 39.63 W.')

    print('\n-- S4. LOAD/EPS reporting: P2-derived 10 W truncation and ARM phase-sum total --')
    for label, p2 in [('three near-40 W synthetic phases', (39.4, 39.7, 39.9)),
                      ('mixed-sign synthetic P2 (-35,10,20)', (-35.0, 10.0, 20.0))]:
        print(f'  Input P2 average {p2} [{label}]')
        for variant in ('v120', 'v112'):
            r = load_eps_registers(variant, p2)
            print(f"    {variant}: raw={r['raw_words']} phase_W={r['phase_reported_w']} "
                  f"total_raw={r['total_raw_word']} total_W={r['total_reported_w']} "
                  f"(true input sum={sum(p2):.1f} W)")
    print('  Reported LOAD/EPS is a clamped/averaged/truncated P2-derived reporting path,')
    print('  not a direct load meter, not P1, and not a Self-use control input.')

    print('\n-- S5. Shared DS law under mode-0 symmetric bounds vs Passive 0/50/400 --')
    print('  Inputs are synthetic 3B7 feedback tuples; outputs are model final_arg (not battery W).')
    scenarios = [
        ('x=-60,y=-220', dict(x=-60.0, y=-220.0)),
        ('x=-60,y=0', dict(x=-60.0, y=0.0)),
        ('x=20,y=-20', dict(x=20.0, y=-20.0)),
        ('x=0,y=0', dict(x=0.0, y=0.0)),
    ]
    for label, kw in scenarios:
        inp = RegInput(**kw)
        line = [f'  {label:<14s}']
        for variant in ('v120', 'v112'):
            self_s = steady(variant, 0, -400, 400, inp, passes=2000)
            pass_s = steady(variant, 0, 50, 400, inp, passes=2000)
            line.append(f"{variant} self final={self_s.final_arg:+8.2f} helper={self_s.helper_out:+8.2f} "
                        f"passive final={pass_s.final_arg:+8.2f}")
        print(' | '.join(line))
    print('  Mode 0 bypasses the ARM Passive mode-3 handler but reuses the same DS regulation;')
    print('  symmetric Blo=-Pmax/Bup=+Pmax removes Passive Blo=+50 W charge forcing in the model.')

    print('\n-- S6. Validation limits/assumptions --')
    print('  * P2_i, runtime p17 slot occupancy/order, K bias, 3B7/3BD/3C4/3C5/3C6/3DF/3DE flags,')
    print('    V120 config/status/threshold fields and Pmax helper physical scaling are unobserved.')
    print('  * LOAD/EPS total is frame-coherent phase sum; sequential block reads may differ transiently.')
    print('  * Reported labor phase means are quantized 10 W registers and mask-unsupported as phase power.')
    print('  * No fitted constants, no physical validation, and no production controller authority are claimed.')


if __name__ == '__main__':
    if '--channel-state' in sys.argv:
        channel_state_transition_scenarios()
        sys.exit(0)
    if '--self-use' in sys.argv:
        selfuse_experiments()
        sys.exit(0)
    if '--passive-minimum' in sys.argv:
        passive_minimum_experiments()
        sys.exit(0)
    if '--active-feedback' in sys.argv:
        active_feedback_experiments()
        sys.exit(0)
    if '--extended' in sys.argv:
        extended_experiments()
        sys.exit(0)
    print('== Handler-only storage comparison (flag=1) ==')
    s1=State(); s2=State()
    handler_v120(s1,400,50,0,flag=1)
    handler_v112(s2,400,50,0,flag=1)
    print('V120:', {'gdes':s1.gdes,'t_up(3C2@36)':s1.t_up,'t_lo(3C2@18)':s1.t_lo,'flag38':s1.flag38})
    print('V112:', {'gdes':s2.gdes,'t_up(3C2@32)':s2.t_up,'t_lo(3C2@2e)':s2.t_lo})
    # flag0 behavior
    s1=State(); s2=State(); s1.prev16=10; s1.prev1c=200; s2.prev16=10; s2.prev1c=200
    handler_v120(s1,300,50,77,flag=0,f15a_nonzero=False)
    handler_v112(s2,300,50,77,flag=0,f15a_nonzero=False)
    print('flag0 F15A=0 V120:', {'gdes':s1.gdes,'t_up':s1.t_up,'t_lo':s1.t_lo}, 'V112:', {'gdes':s2.gdes,'t_up':s2.t_up,'t_lo':s2.t_lo})
    s1=State(); s2=State(); s1.prev16=10; s1.prev1c=200; s2.prev16=10; s2.prev1c=200
    handler_v120(s1,300,50,77,flag=0,f15a_nonzero=True)
    handler_v112(s2,300,50,77,flag=0,f15a_nonzero=True)
    print('flag0 F15A!=0 V120:', {'gdes':s1.gdes,'t_up':s1.t_up,'t_lo':s1.t_lo}, 'V112:', {'gdes':s2.gdes,'t_up':s2.t_up,'t_lo':s2.t_lo})
    # replay with synthetic zero feedback, 1000 passes/phase
    for variant in ['v120','v112']:
        print('\n==',variant,'replay (zero feedback, 1000 passes/phase) ==')
        rows,_=run_sequence(variant,1000,RegInput(x=0,y=0,z=0,w=0,b=0,c=0,en=1,count=1),{},flag=1,f15a=False)
        print('phase | gdes | t_up | t_lo | U | L | Z | R_slew | sum_out | factor | b_up | b_lo')
        for r in rows: print(' | '.join(map(str,r)))
    # history dependence: same final 0/50/400 reached directly vs after 0/320/400
    print('\n== History-dependence check under synthetic nonzero feedback ==')
    # synthetic input values just to exercise equations; not measurements
    inp=RegInput(x=-10,y=5,z=0,w=0,b=50,c=0,en=1,count=1)
    for variant in ['v120','v112']:
        # direct: mode3 then schedule 0/50/400, 3000 passes
        sA=State(); h=handler_v120 if variant=='v120' else handler_v112; st=reg_v120 if variant=='v120' else reg_v112
        h(sA,0,0,0,1); [st(sA,inp,{}) for _ in range(100)]
        h(sA,400,50,0); [st(sA,inp,{}) for _ in range(3000)]
        sB=State(); h(sB,0,0,0,1); [st(sB,inp,{}) for _ in range(100)]
        h(sB,400,320,0); [st(sB,inp,{}) for _ in range(1000)]
        h(sB,400,50,0); [st(sB,inp,{}) for _ in range(3000)]
        keys=['u','l','f30','f32','f2c','z','q','r24','a3c','r1e','factor','b_up','b_lo','f26','c07','c0d','c08','c0a','c0c','c09','c05','c06']
        print(variant,'direct final:',{k:round(getattr(sA,k),3) if isinstance(getattr(sA,k),float) else getattr(sA,k) for k in keys})
        print(variant,'after 320 :',{k:round(getattr(sB,k),3) if isinstance(getattr(sB,k),float) else getattr(sB,k) for k in keys})
        print(variant,'final_arg direct/after',round(sA.final_arg,3),round(sB.final_arg,3))
