#!/usr/bin/env python3
"""State-specific ARI control-authority correction for §9.22.

Read-only over preserved private evidence and the offline DS equations model.
The previous §9.21 combined a zero-PV pre-trigger Gdes sweep with a zero-PV
post-trigger Blo sweep.  This tool reconstructs matrices per operating state,
searches all preserved histories for independent Gdes changes during
established Blo tracking, models verified firmware equations for Gdes/Bup
under active bounds, and records Q zero-PV status and a minimal experiment.

No device, gateway, service, database, network or firmware was contacted.
Unmeasured sensitivities are explicit ``unknown``/``not_applicable`` never 0.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_control_authority as aca  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'models'))
import simulate_ds_passive as ds  # noqa: E402

UTC = timezone.utc
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
       7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 12: 2.179, 13: 2.160,
       14: 2.145, 15: 2.131, 20: 2.086, 30: 2.042}


def tcrit(df: int) -> float:
    if df <= 0:
        return float('nan')
    if df in T95:
        return T95[df]
    for k in sorted(T95):
        if k >= df:
            return T95[k]
    return 1.96


def fit_xy(xs, ys):
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys)
             if x is not None and y is not None and math.isfinite(float(x)) and math.isfinite(float(y))]
    n = len(pairs)
    if n < 2:
        return {'n': n, 'slope': None, 'intercept': None, 'slope_se': None,
                'slope_ci95': None, 'residual_sd': None, 'r2': None}
    mx = statistics.fmean(x for x, _ in pairs)
    my = statistics.fmean(y for _, y in pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    if sxx == 0:
        return {'n': n, 'slope': None, 'intercept': None, 'slope_se': None,
                'slope_ci95': None, 'residual_sd': None, 'r2': None}
    slope = sum((x - mx) * (y - my) for x, y in pairs) / sxx
    intercept = my - slope * mx
    residuals = [y - (intercept + slope * x) for x, y in pairs]
    sse = sum(r * r for r in residuals)
    df = n - 2
    rsd = math.sqrt(sse / df) if df > 0 else 0.0
    se = rsd / math.sqrt(sxx) if df > 0 else None
    t = tcrit(df) if df > 0 else None
    sst = sum((y - my) ** 2 for _, y in pairs)
    return {
        'n': n, 'slope': slope, 'intercept': intercept,
        'slope_se': se,
        'slope_ci95': ([slope - t * se, slope + t * se] if se is not None and t is not None else None),
        'residual_sd': rsd, 'r2': (1.0 - sse / sst if sst > 0 else None),
    }


def load_data(evidence_root: Path):
    db_candidates = sorted(evidence_root.glob('experiment-*/control-audit-snapshot.sqlite'),
                           key=lambda p: p.parent.name)
    if not db_candidates:
        raise SystemExit('No preserved control-audit snapshot')
    audit = aca.load_audit(db_candidates[-1])
    dec19_raw = {}
    for snap in sorted(evidence_root.glob('experiment-20261219*')):
        path = next((p for p in (snap / 'ari_decoded.csv.gz', snap / 'ari_decoded.csv') if p.exists()), None)
        if path is None:
            continue
        loaded, _ = aca.load_csv_decoded(path)
        for cid, c in loaded.items():
            dec19_raw.setdefault(cid, c)
    dec19 = aca.finalize_cycles(dec19_raw, aca.DEVICE_ARI)
    aca.annotate_cycles_with_state(dec19, audit, aca.DEVICE_ARI)
    bundle = evidence_root / 'experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z'
    raw21 = {}
    if (bundle / 'measurements.jsonl.gz').exists():
        raw21, _ = aca.load_measurement_jsonl(bundle / 'measurements.jsonl.gz')
    ari21 = aca.finalize_cycles(raw21, aca.DEVICE_ARI)
    lab21 = aca.finalize_cycles(raw21, aca.DEVICE_LAB)
    aca.annotate_cycles_with_state(ari21, audit, aca.DEVICE_ARI)
    aca.annotate_cycles_with_state(lab21, audit, aca.DEVICE_LAB)
    ari_cmds = [c for c in audit['commands'] if c['device_id'] == aca.DEVICE_ARI]
    lab_cmds = [c for c in audit['commands'] if c['device_id'] == aca.DEVICE_LAB]
    ari19_rows = aca.extract_command_windows(ari_cmds, dec19, aca.DEVICE_ARI,
                                             'ari_dec19_combined_ts', audit, {}, {})
    ari21_rows = aca.extract_command_windows(ari_cmds, ari21, aca.DEVICE_ARI,
                                             'ari_dec21_bundle', audit, {}, {})
    lab21_rows = aca.extract_command_windows(lab_cmds, lab21, aca.DEVICE_LAB,
                                             'labor_dec21_bundle', audit, {}, {})
    snapshots = aca.build_snapshot_rows(audit)
    return audit, dec19, ari21, lab21, ari19_rows, ari21_rows, lab21_rows, snapshots


def matrix_cell(value, status, ci=None, note=None):
    out = {'value': value, 'status': status, 'slope_ci95': ci}
    if note:
        out['note'] = note
    return out


def build_state_matrices(ari19_rows, ari21_rows, snapshots):
    r19 = [x['_row'] for x in ari19_rows]
    r21 = [x['_row'] for x in ari21_rows]
    passive_schedule = [x for x in r19 if x['state_mode'] == 3
                        and x['pv_zero_all'] and x['command_type'] == 'combined_passive_target'
                        and x['action'] == 'apply' and (x['state_blo_w'] or 0) > 0]
    triggered = [x for x in passive_schedule if (x['battery_power_w'] or 0) > 25]
    pretrigger = [x for x in passive_schedule if (x['battery_power_w'] or 0) <= 25]

    # Pre-trigger Gdes matched sweep at fixed Blo=30/Bup=200.
    gdes_pre = [x for x in r19 if x['state_mode'] == 3 and x['pv_zero_all']
                and x['state_blo_w'] == 30 and x['state_bup_w'] == 200
                and x['state_gdes_w'] is not None
                and x['start_utc'] < '2026-12-19T10:12:39']
    gdes_pre_fits = {out: fit_xy([x['state_gdes_w'] for x in gdes_pre],
                                 [x[out] for x in gdes_pre])
                     for out in ('battery_power_w', 'inverter_active_power_total_w',
                                 'pcc_active_power_total_raw_w')}
    # Pre-trigger Blo regression over all zero-PV pre-trigger schedule windows.
    blo_pre_fits = {out: fit_xy([x['state_blo_w'] for x in pretrigger],
                                [x[out] for x in pretrigger])
                    for out in ('battery_power_w', 'inverter_active_power_total_w',
                                'pcc_active_power_total_raw_w')}
    # Post-trigger zero-PV Blo fits (same six windows as §9.21).
    blo_post_fits = {out: fit_xy([x['state_blo_w'] for x in triggered],
                                 [x[out] for x in triggered])
                     for out in ('battery_power_w', 'inverter_active_power_total_w',
                                 'pcc_active_power_total_raw_w')}

    # PV-supported established Blo-tracking windows: Dec21 full series + Dec19 11:07-11:10.
    def is_tracking(r):
        blo = r.get('state_blo_w')
        bat = r.get('battery_power_w')
        if blo is None or bat is None or blo <= 0:
            return False
        return abs(bat - blo) <= max(10.0, 0.2 * blo)
    pv_est = [x for x in (r19 + r21)
              if x['state_mode'] == 3 and not x['pv_zero_all']
              and x['command_type'] == 'combined_passive_target'
              and x['action'] == 'apply' and is_tracking(x)
              and (x['start_utc'].startswith('2026-12-21T20:')
                   or x['start_utc'].startswith('2026-12-19T11:0'))]
    pv_dec21 = [x for x in pv_est if x['start_utc'].startswith('2026-12-21')]
    pv_dec19 = [x for x in pv_est if x['start_utc'].startswith('2026-12-19')]
    def fit_set(rows):
        return {out: fit_xy([x['state_blo_w'] for x in rows], [x[out] for x in rows])
                for out in ('battery_power_w', 'inverter_active_power_total_w',
                            'pcc_active_power_total_raw_w')}
    pv_fits = {'dec21_window': fit_set(pv_dec21), 'dec19_b51_window': fit_set(pv_dec19),
               'combined': fit_set(pv_est)}

    # PV-supported Gdes sweep at fixed Blo=200/Bup=400 on Dec19 b51 (below threshold).
    gdes_pv = [x for x in r19 if x['state_mode'] == 3 and not x['pv_zero_all']
               and x['state_gdes_w'] is not None
               and x['state_blo_w'] == 200 and x['state_bup_w'] == 400
               and x['start_utc'].startswith('2026-12-19T11:0')]
    gdes_pv_fits = {out: fit_xy([x['state_gdes_w'] for x in gdes_pv],
                                [x[out] for x in gdes_pv])
                    for out in ('battery_power_w', 'inverter_active_power_total_w',
                                'pcc_active_power_total_raw_w')}

    unknown = matrix_cell(None, 'unknown_unmeasured_in_this_state')
    na = matrix_cell(None, 'not_applicable_inactive_schedule')
    states = {
        'selfuse': {
            'description': 'Mode 0 Self-use; Passive Gdes/Blo/Bup schedule is not active; no writable Self-use battery/grid target.',
            'zero_pv_observations': 'four zero-PV Self-use state runs, battery -63.7..-35.9 W, inverter +63.7..+76.5 W, raw PCC -11.3..-0.15 W; no positive-charge target observed',
            'inputs': {
                'gdes_w': {'battery_power_w': na, 'inverter_active_power_total_w': na, 'pcc_active_power_total_raw_w': na},
                'blo_w': {'battery_power_w': na, 'inverter_active_power_total_w': na, 'pcc_active_power_total_raw_w': na},
                'bup_w': {'battery_power_w': na, 'inverter_active_power_total_w': na, 'pcc_active_power_total_raw_w': na},
                'q_raw': {
                    'battery_power_w': matrix_cell(None, 'unknown_zero_pv; PV-supported full-scale step confounded/nonmonotonic', note='Dec19 flags=3 Q=0/-1000/+1000: battery +86.84/-32.61/-67.83 W; active authority not established'),
                    'inverter_active_power_total_w': matrix_cell(None, 'unknown_zero_pv; PV-supported full-scale step nonmonotonic', note='+82.63/+126.52/+54.78 W'),
                    'pcc_active_power_total_raw_w': matrix_cell(None, 'unknown_zero_pv; PV-supported reported PCC within ~10 W quantization', note='-11.05/-3.91/-2.61 W'),
                },
            },
            'rank': 'not_identifiable (no active schedule axes; zero-PV Q unmeasured)',
        },
        'passive_pre_trigger_zero_pv': {
            'description': 'Passive mode3 zero reported PV before the Dec19 high-Blo transition (hidden/state-gated low-charge branch).',
            'inputs': {
                'gdes_w': {
                    out: matrix_cell(gdes_pre_fits[out]['slope'], 'measured_local_no_detectable_response',
                                     gdes_pre_fits[out]['slope_ci95'])
                    for out in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')
                },
                'blo_w': {
                    out: matrix_cell(blo_pre_fits[out]['slope'], 'measured_weak_low_branch_confounded_with_history',
                                     blo_pre_fits[out]['slope_ci95'])
                    for out in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')
                },
                'bup_w': {'battery_power_w': unknown, 'inverter_active_power_total_w': unknown, 'pcc_active_power_total_raw_w': unknown},
                'q_raw': {'battery_power_w': unknown, 'inverter_active_power_total_w': unknown, 'pcc_active_power_total_raw_w': unknown},
            },
            'gdes_points_n': len(gdes_pre),
            'blo_points_n': len(pretrigger),
            'gdes_context': 'Blo=30/Bup=200, Gdes -53..400 W; battery 1.8..10.0 W, raw PCC -50.6..-58.7 W',
            'blo_context': 'Blo 15..136 W, Gdes varied -53..400 W; battery 1.8..20.0 W, raw PCC -50.6..-58.7 W',
            'bup_note': 'all observed charge 1.8..20 W far below tested Bup 200/400 W; no matched fixed-Blo/Gdes Bup sweep; unknown not zero',
            'q_note': 'no Q/PF command was applied in this Passive state',
            'rank': 'not identifiable beyond measured weak local Gdes/Blo slopes; Bup/Q unknown',
        },
        'passive_post_trigger_zero_pv': {
            'description': 'Passive mode3 zero reported PV after the Dec19 high-Blo transition (established Blo-tracking branch).',
            'inputs': {
                'gdes_w': {'battery_power_w': matrix_cell(None, 'unknown_unmeasured_in_this_state', note='no independent Gdes change occurred after the zero-PV trigger; pre-trigger Gdes sweep and PV-supported Gdes tests are different operating states'),
                           'inverter_active_power_total_w': matrix_cell(None, 'unknown_unmeasured_in_this_state'),
                           'pcc_active_power_total_raw_w': matrix_cell(None, 'unknown_unmeasured_in_this_state')},
                'blo_w': {
                    out: matrix_cell(blo_post_fits[out]['slope'], 'measured_local_triggered_branch',
                                     blo_post_fits[out]['slope_ci95'])
                    for out in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')
                },
                'bup_w': {'battery_power_w': matrix_cell(None, 'unknown_unmeasured_in_this_state', note='all zero-PV post-trigger Blo 50..330 W had Bup=400 W and never bound'),
                          'inverter_active_power_total_w': unknown, 'pcc_active_power_total_raw_w': unknown},
                'q_raw': {'battery_power_w': unknown, 'inverter_active_power_total_w': unknown, 'pcc_active_power_total_raw_w': unknown},
            },
            'blo_points_n': len(triggered),
            'rank': 'unknown (measured Blo column gives rank >=1; Gdes/Bup/Q columns unmeasured, rank cannot be 1-proven)',
            'correction': '§9.21 mixed pre-trigger Gdes (~0) with post-trigger Blo (~1) into one rank-1 matrix; that cross-state matrix and the resulting unconditional rank-one claim are invalid.',
        },
        'passive_pv_supported': {
            'description': 'PV-reported nonzero Passive operation; multiple history/excitation sub-contexts preserved and labelled separately.',
            'inputs': {
                'gdes_w': {
                    'battery_power_w': matrix_cell(None, 'measured_direction_threshold_and_nonlinear; no single linear slope',
                                                   note='Dec19 Blo200/Bup400 g=-100..+100: bat exactly 200 W (g+100 at/below threshold, g<=0 lower-bound pinned); Dec20 snapshot Blo350/Bup400 g=-300->+300 raised bat 350->400 (Bup cap), g=+100/0 returned 350'),
                    'inverter_active_power_total_w': matrix_cell(gdes_pv_fits['inverter_active_power_total_w']['slope'], 'measured_no_detectable_response_below_threshold',
                                                                 gdes_pv_fits['inverter_active_power_total_w']['slope_ci95'],
                                                                 note='Dec19 Blo200 g=-100..+100; snapshot Dec20 high-g regime changes inverter to -160/-220 W at g=-300/+300 with PV/load drift'),
                    'pcc_active_power_total_raw_w': matrix_cell(gdes_pv_fits['pcc_active_power_total_raw_w']['slope'], 'measured_no_detectable_response_below_threshold',
                                                                gdes_pv_fits['pcc_active_power_total_raw_w']['slope_ci95'],
                                                                note='Dec19 Blo200 g=-100..+100; snapshot high-g regime raw PCC -230/-290 W with PV/load confound'),
                },
                'blo_w': {
                    out: matrix_cell(pv_fits['combined'][out]['slope'], 'measured_local_established_tracking_pv_supported',
                                     pv_fits['combined'][out]['slope_ci95'])
                    for out in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w')
                },
                'bup_w': {
                    'battery_power_w': matrix_cell(None, 'piecewise_bound_measured_cap; slope depends_binding', note='Bup=400 bound observed when g=+300/Blo=350 snapshot bat=400; below-cap Bup changes nonbinding; Bup=Blo pins output at Bup; zero-PV post-trigger binding unmeasured'),
                    'inverter_active_power_total_w': matrix_cell(None, 'bound_effect_static; paired_snapshot_confounded'),
                    'pcc_active_power_total_raw_w': matrix_cell(None, 'bound_effect_static; paired_snapshot_confounded'),
                },
                'q_raw': {'battery_power_w': unknown, 'inverter_active_power_total_w': unknown, 'pcc_active_power_total_raw_w': unknown},
            },
            'blo_points_n': len(pv_est),
            'blo_fits': pv_fits,
            'gdes_points_n': len(gdes_pv),
            'gdes_fits_below_threshold': gdes_pv_fits,
            'rank': 'not fully identifiable: Blo local slope measured; Gdes nonlinear/threshold; Bup binding piecewise; Q unmeasured',
        },
    }
    # Strip bulky fit internals from matrix cells? Keep fits separately.
    return states, {
        'pretrigger_points': pretrigger,
        'triggered_points': triggered,
        'pv_established_points': pv_est,
        'gdes_pre_points': gdes_pre,
        'gdes_pv_points': gdes_pv,
    }


def search_independent_gdes_changes(audit, snapshots, ari19_rows, ari21_rows):
    """All independent Gdes changes with fixed Blo/Bup and sustained hold."""
    changes = []
    rows20 = [x['_row'] for x in ari19_rows] + [x['_row'] for x in ari21_rows]
    ts_ids = {r['command_audit_id'] for r in rows20 if r.get('command_audit_id')}
    # Snapshot-only command history (covers Dec18/20; skip commands with preserved time series).
    by_session = collections.defaultdict(list)
    for sr in snapshots:
        if sr['device_id'] == aca.DEVICE_ARI and sr['command_type'] == 'combined_passive_target' and sr['action'] == 'apply':
            by_session[sr['session_id']].append(sr)
    for sid, rows in by_session.items():
        rows.sort(key=lambda r: (r['recorded_at_utc'], r['command_audit_id']))
        for i in range(len(rows) - 1):
            a, b = rows[i], rows[i + 1]
            if a.get('command_audit_id') in ts_ids:
                continue
            if a.get('after_mode') != 3 or b.get('after_mode') != 3:
                continue
            ga, gb = a.get('after_gdes_w'), b.get('after_gdes_w')
            ba, bb = a.get('after_blo_w'), b.get('after_blo_w')
            ua, ub = a.get('after_bup_w'), b.get('after_bup_w')
            if None in (ga, gb, ba, bb, ua, ub) or ga == gb or ba != bb or ua != ub:
                continue
            delay = a.get('next_snapshot_delay_s')
            if delay is None or delay < 8:
                continue
            pv = a.get('pv_power_w')
            bup_binding = (a.get('next_snapshot_battery_power_w') is not None and ua is not None
                           and abs(a['next_snapshot_battery_power_w'] - ua) <= 5.0
                           and ba < ua)
            changes.append({
                'source': 'audit_snapshot_sequence',
                'session_id': sid,
                'command_audit_id': a['command_audit_id'],
                'recorded_at_utc': a['recorded_at_utc'],
                'hold_s_until_next_schedule': delay,
                'gdes_w': {'from': ga, 'to': gb},
                'blo_w': ba, 'bup_w': ua,
                'pv_reported_w_at_start': pv,
                'observed_under_first_setting': {
                    'battery_power_w': a.get('next_snapshot_battery_power_w'),
                    'inverter_active_power_total_w': a.get('next_snapshot_inverter_active_power_total_w'),
                    'pcc_active_raw_w': a.get('next_snapshot_pcc_active_power_total_raw_w'),
                    'pv_reported_w': a.get('next_snapshot_pv_power_w'),
                },
                'blo_tracking_observed': (a.get('next_snapshot_battery_power_w') is not None
                                          and abs(a['next_snapshot_battery_power_w'] - ba) <= max(10.0, 0.2 * abs(ba))),
                'bup_binding_observed': bup_binding,
                'state_class': ('pv_reported_nonzero' if (pv or 0) > 0.1 else ('zero_pv_post_trigger' if (a.get('next_snapshot_battery_power_w') or 0) > 25 else 'zero_pv_pre_trigger')),
                'settled_time_series_available': sid.startswith(('b51eb781', 'd0474baa', '0b59ff35')) and False,
                'note': 'snapshot-only endpoint; no settled post-step time series unless separately listed',
            })
    # Time-series command windows for Dec19/Dec21 independent Gdes changes.
    by_sess_ts = collections.defaultdict(list)
    for r in rows20:
        if (r['device_id'] == aca.DEVICE_ARI and r['command_type'] == 'combined_passive_target'
                and r['action'] == 'apply' and r['state_mode'] == 3):
            by_sess_ts[r['session_id']].append(r)
    for sid, rows in by_sess_ts.items():
        rows.sort(key=lambda r: r['start_utc'])
        for i in range(len(rows) - 1):
            a, b = rows[i], rows[i + 1]
            if a['state_gdes_w'] == b['state_gdes_w']:
                continue
            if a['state_blo_w'] != b['state_blo_w'] or a['state_bup_w'] != b['state_bup_w']:
                continue
            # Avoid duplicating snapshot-only source for Dec18/20 (not present here).
            changes.append({
                'source': 'preserved_time_series_window',
                'session_id': sid,
                'command_audit_id': a['command_audit_id'],
                'recorded_at_utc': a['start_utc'],
                'hold_s_until_next_schedule': a.get('duration_s'),
                'gdes_w': {'from': a['state_gdes_w'], 'to': b['state_gdes_w']},
                'blo_w': a['state_blo_w'], 'bup_w': a['state_bup_w'],
                'pv_reported_w_at_start': a.get('pv_mean_w'),
                'observed_under_first_setting': {
                    'battery_power_w': a.get('battery_power_w'),
                    'inverter_active_power_total_w': a.get('inverter_active_power_total_w'),
                    'pcc_active_raw_w': a.get('pcc_active_power_total_raw_w'),
                    'cycles_n': a.get('cycles_n'),
                },
                'blo_tracking_observed': abs((a.get('battery_power_w') or 0) - (a.get('state_blo_w') or 0)) <= max(10.0, 0.2 * abs(a.get('state_blo_w') or 0)),
                'bup_binding_observed': False,
                'state_class': ('pv_reported_nonzero' if not a.get('pv_zero_all') else 'zero_pv_post_trigger'
                                if (a.get('battery_power_w') or 0) > 25 else 'zero_pv_pre_trigger'),
                'settled_time_series_available': True,
                'note': 'guard-settled window mean under first setting (5 s guard)',
            })
    changes.sort(key=lambda c: c['recorded_at_utc'])
    return changes


def firmware_counterfactuals():
    """Deterministic synthetic simulations of verified DS equations."""
    def inp_zero():
        return ds.RegInput(en=1, count=1)
    def inp_fb():
        return ds.RegInput(x=-10.0, y=5.0, b=50.0, c=0.0, en=1, count=1)
    out = {
        'scope': 'Synthetic RegInput/flag scenarios on verified DS equations; not a physical fit or calibrated threshold.',
        'gdes_with_blo_lower_bound_50_bup_400': {},
        'bup_binding_blo_350_gdes_300': {},
        'blo_equals_bup_pin': {},
        'bup_variation_gdes_300_blo_350': {},
    }
    for variant in ('v120', 'v112'):
        rows = []
        for g in (-400, -100, -50, 0, 30, 50, 60, 100, 120, 200, 300, 400):
            s = ds.steady(variant, g, 50, 400, inp_zero(), passes=1500)
            sf = ds.steady(variant, g, 50, 400, inp_fb(), passes=1500)
            rows.append({
                'gdes_w': g,
                'zero_feedback_helper_w': s.helper_out,
                'zero_feedback_final_arg_w': s.final_arg,
                'zero_feedback_lower_bound_pinned': abs(s.helper_out - 50.0) < 1e-6,
                'zero_feedback_upper_bound_pinned': abs(s.helper_out - 400.0) < 1e-6,
                'synthetic_feedback_helper_w': sf.helper_out,
                'synthetic_feedback_final_arg_w': sf.final_arg,
                'synthetic_feedback_lower_bound_pinned': abs(sf.helper_out - 50.0) < 1e-6,
                'synthetic_feedback_upper_bound_pinned': abs(sf.helper_out - 400.0) < 1e-6,
            })
        out['gdes_with_blo_lower_bound_50_bup_400'][variant] = rows
        rows_bind = []
        for bup in (350, 360, 380, 400, 420, 450, 500, 600, 700):
            s = ds.steady(variant, 300, 350, bup, inp_zero(), passes=1500)
            rows_bind.append({
                'bup_w': bup, 'helper_w': s.helper_out, 'final_arg_w': s.final_arg,
                'b_up': s.b_up, 'b_lo': s.b_lo,
                'upper_bound_pinned': abs(s.helper_out - bup) < 1e-6,
            })
        out['bup_variation_gdes_300_blo_350'][variant] = rows_bind
        rows_pin = []
        for blo_bup in (50, 100):
            for g in (-200, 0, 100, 300):
                s = ds.steady(variant, g, blo_bup, blo_bup, inp_zero(), passes=1500)
                rows_pin.append({'blo_w': blo_bup, 'bup_w': blo_bup, 'gdes_w': g,
                                 'helper_w': s.helper_out, 'final_arg_w': s.final_arg})
        out['blo_equals_bup_pin'][variant] = rows_pin
        rows_b = []
        for bup in (350, 380, 400, 450, 500, 600, 700):
            s = ds.steady(variant, 300, 350, bup, inp_zero(), passes=1500)
            rows_b.append({'bup_w': bup, 'helper_w': s.helper_out, 'final_arg_w': s.final_arg})
        out['bup_binding_blo_350_gdes_300'][variant] = rows_b
    return out


def symbolic_firmware_assessment():
    return {
        'verified_equations_source': '§9.14.7-9.14.8 (V120 0x87BA5 / V112 0x88507; ARM->DS B2/00 handler 0x8C5E8/0x8DC73)',
        'gdes_under_active_battery_lower_bound': {
            'answer': 'YES — directionally, for positive/upward demand; NO below the lower-bound clamp threshold.',
            'equation_chain': [
                'Passive B2/00 stores Gdes and clamps Bup/Blo; P4=P5=0 in Passive.',
                'Both variants eventually select Z = Gdes + H (V120 3C2@14; V112 3C2@30) in the Passive middle branch after the >600-pass dwell (V120 may also use packet branch when count>1 and 3DF@36 bit4).',
                'Z enters Q/slew R24, A3C/A24, R1e/F14 and helper argument arg; helper computes H_out = clamp(arg, B_lo, B_up) where B_lo/B_up ramp to Blo/Bup in the normal gate.',
                'While arg is below active B_lo=Blo, output is pinned at Blo: local dH_out/dGdes=0, but Z/integrator state shifts. Once Gdes raises arg above B_lo, H_out increases above Blo until B_up=Bup clamps it; then dH_out/dGdes=0 at the upper cap while dH_out/dBup=+1 for Bup below the unclamped request.',
                'Therefore Gdes can influence the operating point while the lower bound is active in the sense that positive Gdes can lift the request off the Blo floor toward Bup; negative Gdes cannot drive charging below Blo. The quantitative threshold depends on runtime internal feedback/flags/scale and is not calibrated from telemetry.'
            ],
            'observed_corroboration': 'Dec20 0b59ff35 PV-supported Passive Blo=350/Bup=400: snapshot after Gdes=-300 held 312 s reported battery350 W; after Gdes=+300 held 112 s reported battery400 W (=Bup); after Gdes=+100 held 46 s reported battery350 W; after Gdes=0 reported350 W. Dec19 b51 Blo200/Bup400 Gdes=-100..+100 stayed200 W (at/below threshold). No zero-PV post-trigger Gdes test exists.',
        },
        'bup_binding_effect': {
            'answer': 'Bup binding replaces the active request with a hard upper ceiling: further Gdes/Blo increases have zero effect on the limited request, while changing Bup directly moves the ceiling (+1 request per W of Bup) and Bup=Blo pins the output.',
            'observed': 'Dec20 0b59ff35 snapshot battery400 W with Blo350/Bup400/Gdes+300; many PV-supported Blo=Bup=400 snapshots sit at battery400 W; zero-PV post-trigger never bound Bup (Blo<=330<Bup400) and Bup was not independently varied there.',
            'formula': 'H_out=clamp(arg,B_lo,B_up); B_up ramps 0.7/pass to Bup; B_lo ramps to Blo in normal helper gate.',
        },
        'q_under_zero_pv': {
            'firmware_path': 'No Q/PF target (0x1108/0x1109) enters the B2/00 Passive frame or traced DS 87BA5/88507 active-power equations; prior §9.14/§9.16/§9.17 found no verified active DS consumer. Q/PF act on DSP current/reactive control and telemetry/measurement paths; untraced DSP effects remain possible.',
            'empirical_evidence': 'No zero-PV Q/PF experiment exists in preserved histories. PV-supported Self-use Q steps changed reported reactive current/current distribution strongly, but reported active battery changes were nonmonotonic/confounded and reported PCC active stayed near zero within 10 W quantization; no independent DC/AC meter.',
            'could_provide_independent_control_authority': 'Not established and not supported by verified active firmware path. Q cannot supply sustained real active energy; possible apparent active effects are reactive-loss/derating or phase-angle/CT/estimator measurement coupling, not independent real-power/grid-exchange control. A zero-PV Q step with independent metering can only test/measure that coupling; it would not create a real-energy source.',
        },
    }


def minimal_experiment():
    return {
        'status': 'proposal only; not authorized/performed',
        'objective': 'Resolve state-specific zero-PV post-trigger Gdes/Bup sensitivities and test zero-PV Q active coupling using the smallest matched matrix with independent metering.',
        'preconditions': [
            'Separate written authorization, maintenance/operator on site, independent electrical shutdown ready, no active session/outstanding restoration.',
            'Synchronized independent calibrated 3-phase AC/PCC meter (or calibrated independent meter + native CHINT receive-only capture) and independent DC battery clamp/shunt; existing single RS485 owner, 20 ms gap, no extra master.',
            'Zero reported PV interface (or document if impossible, do not substitute PV-supported data); Passive mode3; grid-connected state2; no active faults/BMS protection; stable load/SOC/temperature; existing caps/loads unchanged; charge/export limits within safe authorization.',
        ],
        'state_trigger': 'Establish the triggered zero-PV Passive branch with an authorized high-Blo step (e.g. Blo=320/Bup=400/Gdes=0 as in Dec19), then return to Blo=100 W/Bup=400 W/Gdes=0 and hold until reported battery tracks 100 W.',
        'blocks': [
            {'id': 'Gdes-lower-bound-sweep', 'settings': 'Blo=100, Bup=400 fixed; Gdes = -100, 0, +100, +200, +400 W (each held to settle, with repeat Gdes=0 reference)', 'purpose': 'Map lower-bound pinned region vs positive-Gdes threshold and approach to Bup; test whether Gdes creates independent charging above Blo.'},
            {'id': 'Bup-binding', 'settings': 'Blo=100 fixed; compare Bup=120 vs 400 at Gdes=+200 W; optional Blo=Bup=120 pin check', 'purpose': 'Quantify effective sensitivity under active upper bound (expected cap at Bup, dP_bat/dBup~+1, dP_bat/dGdes~0 when pinned).'},
            {'id': 'Q-zero-PV', 'settings': 'Stable triggered Blo=100/Bup=400/Gdes=0; flags=0 baseline, flags=3 Q=0, -100%, +100%, restore', 'purpose': 'Test whether zero-PV Q changes only reactive current/measurement or also independent-meter active battery/PCC; distinguish physical active loss from meter phase-angle/estimator effect. Do not repeat PV-supported Q/PF sweeps.'},
        ],
        'measurements': 'Full guarded pre/post windows for all existing telemetry (battery V/I/P/SOC, inverter/AC/PCC/LOAD/EPS phases P/Q/S/PF/current, PV, DC bus, mode/schedule/remote readbacks) plus synchronized independent AC/PCC and DC battery records; raw words/timestamps/missingness preserved.',
        'minimum_decision_logic': 'No numeric sensitivity from a cell is accepted unless the setting is settled, matched to load/PV/temperature/SOC and independently metered. If Gdes positive raises physical battery charge above Blo and moves independent grid exchange, state-specific matrix has a second active axis above Blo (coupled to energy balance); if it only moves reported values, classify measurement/estimator; if Bup caps, matrix is piecewise with upper-bound regime; Q is rejected as independent real-energy authority if independent DC/AC does not confirm sustained physical charging without grid source.',
        'restore': 'Restore flags=0/Q=0, schedule=0/0/0, mode=0 and verify exact immediate/auxiliary readbacks; keep all protections and caps unchanged.',
    }


def make_matrix_svg(states, out_path: Path):
    width, height = 1300, 760
    left, top = 40, 90
    cols = [('gdes_w', 'Gdes'), ('blo_w', 'Blo'), ('bup_w', 'Bup'), ('q_raw', 'Q')]
    state_order = ['selfuse', 'passive_pre_trigger_zero_pv', 'passive_post_trigger_zero_pv', 'passive_pv_supported']
    titles = ['Self-use', 'Passive pre-trigger zero-PV', 'Passive post-trigger zero-PV', 'PV-supported Passive']
    cw, ch = 300, 150
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
         '<rect width="100%" height="100%" fill="#ffffff"/>',
         '<text x="40" y="30" font-family="sans-serif" font-size="18" font-weight="bold" fill="#111">State-specific ARI control sensitivity matrices (outputs: battery / inverter AC / PCC raw)</text>',
         '<text x="40" y="50" font-family="sans-serif" font-size="11" fill="#444">Corrects §9.21 cross-state rank-one combination: each operating state is separate; unknown cells are NOT zero. Units: W per W input (or per raw Q unit).</text>']
    for j, (_, lab) in enumerate(cols):
        p.append(f'<text x="{left+215+j*cw+cw/2:.1f}" y="{top-15}" text-anchor="middle" font-family="sans-serif" font-size="13" font-weight="bold" fill="#111">{lab}</text>')
    for i, key in enumerate(state_order):
        y = top + i * ch
        p.append(f'<text x="{left}" y="{y+30}" font-family="sans-serif" font-size="13" font-weight="bold" fill="#111">{titles[i]}</text>')
        p.append(f'<text x="{left}" y="{y+48}" font-family="sans-serif" font-size="9" fill="#555">{"".join([])}</text>')
        for j, (ik, _) in enumerate(cols):
            cell = states[key]['inputs'][ik]
            # Summarize three outputs compactly.
            outs = ['battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w']
            lines = []
            any_val = False
            any_unknown = False
            for out, oname in zip(outs, ('Bat', 'Inv', 'PCC')):
                c = cell[out]
                if c.get('value') is not None:
                    any_val = True
                    ci = c.get('slope_ci95')
                    if ci:
                        lines.append(f"{oname}: {c['value']:+.3f} [{ci[0]:+.2f},{ci[1]:+.2f}]")
                    else:
                        lines.append(f"{oname}: {c['value']:+.3f}")
                elif c.get('status', '').startswith('not_applicable'):
                    lines.append(f'{oname}: N/A')
                else:
                    any_unknown = True
                    lines.append(f'{oname}: unknown')
            if any_val and not any_unknown:
                fill = '#e8f1fb'
            elif any_val and any_unknown:
                fill = '#fff2cc'
            elif all(cell[o].get('status', '').startswith('not_applicable') for o in outs):
                fill = '#eeeeee'
            else:
                fill = '#fce4d6'
            x = left + 215 + j * cw
            p.append(f'<rect x="{x:.1f}" y="{y+10:.1f}" width="{cw-8}" height="{ch-22}" fill="{fill}" stroke="#777"/>')
            for k, line in enumerate(lines):
                p.append(f'<text x="{x+6:.1f}" y="{y+32+k*16}" font-family="sans-serif" font-size="10" fill="#111">{aca.svg_escape(line)}</text>')
            note = cell['battery_power_w'].get('note') or ''
            if note:
                short = note[:52] + ('…' if len(note) > 52 else '')
                p.append(f'<text x="{x+6:.1f}" y="{y+95:.1f}" font-family="sans-serif" font-size="8" fill="#555">{aca.svg_escape(short)}</text>')
            if cell['battery_power_w'].get('status') == 'unknown_unmeasured_in_this_state':
                p.append(f'<text x="{x+6:.1f}" y="{y+112:.1f}" font-family="sans-serif" font-size="8" fill="#8a3b00">unmeasured in this state (never zero)</text>')
            elif 'piecewise' in cell['battery_power_w'].get('status', ''):
                p.append(f'<text x="{x+6:.1f}" y="{y+112:.1f}" font-family="sans-serif" font-size="8" fill="#8a3b00">bound/binding regime, not linear</text>')
            elif 'direction_threshold' in cell['battery_power_w'].get('status', ''):
                p.append(f'<text x="{x+6:.1f}" y="{y+112:.1f}" font-family="sans-serif" font-size="8" fill="#8a3b00">threshold/saturation regime</text>')
    p.append('</svg>')
    out_path.write_text('\n'.join(p) + '\n', encoding='utf-8')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default='.private-evidence')
    ap.add_argument('--output-dir', default=None)
    ap.add_argument('--plots-dir', default=None)
    args = ap.parse_args()
    root = Path(args.evidence_root)
    out_dir = Path(args.output_dir) if args.output_dir else root / 'research-output' / 'state-specific-authority'
    plots_dir = Path(args.plots_dir) if args.plots_dir else out_dir / 'plots'
    out_dir.mkdir(parents=True, exist_ok=True)
    plots_dir.mkdir(parents=True, exist_ok=True)
    audit, dec19, ari21, lab21, ari19_rows, ari21_rows, lab21_rows, snapshots = load_data(root)
    states, raw_sets = build_state_matrices(ari19_rows, ari21_rows, snapshots)
    gdes_changes = search_independent_gdes_changes(audit, snapshots, ari19_rows, ari21_rows)
    fw = firmware_counterfactuals()
    symbolic = symbolic_firmware_assessment()
    summary = {
        'contract': 'ari_state_specific_control_authority_v1',
        'source_evidence_root_name': root.name,
        'correction': {
            'supersedes': '§9.21 combined cross-state Gdes/Blo matrix, rank-one conclusion and C classification',
            'specific_error': 'Gdes zero-PV sensitivity was measured only before the high-Blo trigger; Blo sensitivity was measured after the trigger. Combining those rows into one Jacobian is invalid.',
            'corrected_classification': 'B — missing measurements/experiments',
            'classification_reason': ('State-separated evidence leaves Gdes/Bup/Q in the zero-PV post-trigger state unmeasured and leaves zero-PV Q untested; verified firmware shows Gdes can lift the lower-bound-limited request above Blo toward Bup, and Bup binding changes even the PV-supported sensitivity. The previous unconditional rank-one/C conclusion is therefore not established; a small matched zero-PV experiment with independent meters is required.'),
        },
        'state_matrices': states,
        'independent_gdes_changes_during_established_blo_tracking': gdes_changes,
        'firmware_counterfactuals': fw,
        'symbolic_firmware_assessment': symbolic,
        'smallest_informative_experiment': minimal_experiment(),
        'evidence_counts': {
            'ari_19_command_windows': len(ari19_rows),
            'ari_21_command_windows': len(ari21_rows),
            'snapshot_rows': len(snapshots),
            'independent_gdes_change_records': len(gdes_changes),
        },
    }
    (out_dir / 'state_specific_authority_summary.json').write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8')
    # CSV of Gdes change history
    with (out_dir / 'gdes_independent_changes.csv').open('w', newline='', encoding='utf-8') as f:
        fields = ['source', 'session_id', 'command_audit_id', 'recorded_at_utc',
                  'hold_s_until_next_schedule', 'gdes_from_w', 'gdes_to_w', 'blo_w', 'bup_w',
                  'pv_reported_w_at_start', 'battery_power_w', 'inverter_active_power_total_w',
                  'pcc_active_raw_w', 'blo_tracking_observed', 'bup_binding_observed',
                  'state_class', 'settled_time_series_available', 'note']
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for c in gdes_changes:
            obs = c.get('observed_under_first_setting', {})
            w.writerow({
                'source': c['source'], 'session_id': c['session_id'],
                'command_audit_id': c['command_audit_id'],
                'recorded_at_utc': c['recorded_at_utc'],
                'hold_s_until_next_schedule': c.get('hold_s_until_next_schedule'),
                'gdes_from_w': c['gdes_w']['from'], 'gdes_to_w': c['gdes_w']['to'],
                'blo_w': c.get('blo_w'), 'bup_w': c.get('bup_w'),
                'pv_reported_w_at_start': c.get('pv_reported_w_at_start'),
                'battery_power_w': obs.get('battery_power_w'),
                'inverter_active_power_total_w': obs.get('inverter_active_power_total_w'),
                'pcc_active_raw_w': obs.get('pcc_active_raw_w'),
                'blo_tracking_observed': c.get('blo_tracking_observed'),
                'bup_binding_observed': c.get('bup_binding_observed'),
                'state_class': c.get('state_class'),
                'settled_time_series_available': c.get('settled_time_series_available'),
                'note': c.get('note'),
            })
    make_matrix_svg(states, plots_dir / '04_state_specific_sensitivity_matrices.svg')
    print(json.dumps({
        'output_dir': str(out_dir),
        'corrected_classification': summary['correction']['corrected_classification'],
        'gdes_change_records': len(gdes_changes),
        'states': list(states.keys()),
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
