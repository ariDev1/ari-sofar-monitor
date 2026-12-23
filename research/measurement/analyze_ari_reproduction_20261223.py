#!/usr/bin/env python3
"""Read-only analysis of the 2026-12-23 ~21:15 UTC ARI passive request reproduction.

Consumes preserved private JSONL/SQLite evidence only. No device, gateway,
production service, database write, network or configuration access. Raw
evidence stays outside Git; this script writes sanitized summary JSON/CSV to an
explicit output directory.

The key event is:
* previous successful mode-3 Passive session restored to schedule 0/0/0 at
  21:13:54.710 UTC without changing mode 3;
* battery power returned to exactly 0 W during the zero-schedule interval;
* a new software session started at 21:14:39.757 UTC and directly wrote
  Gdes=-100/Blo=100/Bup=400 at 21:15:05.377 UTC, with no new high-Blo command;
* battery power returned to +100 W by the next available sample (~2.4 s) and
  held +100 W through the preserved end of the bundle.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_favourable_charging_20261223 import (  # noqa: E402
    find_telemetry_base,
    iso,
    load_telemetry,
    parse_ts,
    rnd,
    stat_block,
    verify_bundle_manifest,
    window_metrics,
)

CONTRACT = 'ari_reproduction_20261223_v1'
DEFAULT_BUNDLE = 'observation-20261223T2115Z-ari-reproduction'
DEFAULT_REFERENCE = 'observation-20261223T2031Z-ari-favourable-charging'
AUDIT_START = '2026-12-23T20:20:00+00:00'
AUDIT_END = '2026-12-23T21:20:00+00:00'

WINDOWS = {
    'reference_settled_full': ('2026-12-23T20:28:00+00:00', '2026-12-23T20:38:17+00:00'),
    'reference_settled_120s': ('2026-12-23T20:28:00+00:00', '2026-12-23T20:30:00+00:00'),
    'reference_late_2048_2113': ('2026-12-23T20:48:00+00:00', '2026-12-23T21:13:50+00:00'),
    'pre_restore_tracked': ('2026-12-23T21:12:30+00:00', '2026-12-23T21:13:50+00:00'),
    'restore_transition': ('2026-12-23T21:13:54+00:00', '2026-12-23T21:14:05+00:00'),
    'zero_schedule_idle': ('2026-12-23T21:14:00+00:00', '2026-12-23T21:15:00+00:00'),
    'apply_transition': ('2026-12-23T21:15:05+00:00', '2026-12-23T21:15:15+00:00'),
    'reproduction_settled_120s': ('2026-12-23T21:15:15+00:00', '2026-12-23T21:17:15+00:00'),
}

COMPACT_METRICS = (
    'battery1_power', 'battery1_current', 'battery1_voltage',
    'battery1_temperature', 'battery1_soc', 'battery1_soh',
    'inverter_active_power_total', 'inverter_active_power_l1',
    'inverter_active_power_l2', 'inverter_active_power_l3',
    'inverter_current_l1', 'inverter_current_l2', 'inverter_current_l3',
    'pcc_active_power_total', 'pcc_active_power_l1', 'pcc_active_power_l2',
    'pcc_active_power_l3', 'pcc_current_l1', 'pcc_current_l2',
    'pcc_current_l3', 'ac_voltage_l1', 'ac_voltage_l2', 'ac_voltage_l3',
    'ac_frequency', 'active_power_load_system_reported',
    'load_active_power_total', 'load_active_power_l1', 'load_active_power_l2',
    'load_active_power_l3', 'pv1_power', 'pv2_power', 'dc_bus_voltage',
    'pcc_reactive_power_total', 'inverter_reactive_power_total',
    'pcc_apparent_power_total_reported', 'power_factor_total_reported',
)


def audit_chronology(db_path: Path, start=AUDIT_START, end=AUDIT_END) -> dict:
    """Extract bounded session/command/event chronology from the audit snapshot."""
    if not db_path.exists():
        return {'available': False}
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    start_dt, end_dt = parse_ts(start), parse_ts(end)
    sessions = []
    for row in con.execute(
            'SELECT session_id, started_at, finished_at, device_id, firmware, status, '
            'physical_transmission FROM control_sessions WHERE device_id=? ORDER BY started_at',
            ('inverter_home',)):
        st = parse_ts(row['started_at'])
        en = parse_ts(row['finished_at']) if row['finished_at'] else None
        if st <= end_dt and (en is None or en >= start_dt):
            sessions.append({
                'session_id': row['session_id'], 'started_at': iso(st),
                'finished_at': iso(en) if en else None, 'status': row['status'],
                'firmware': row['firmware'],
                'physical_transmission': row['physical_transmission'],
            })
    commands = []
    for row in con.execute(
            'SELECT * FROM physical_commands WHERE device_id=? ORDER BY recorded_at',
            ('inverter_home',)):
        t = parse_ts(row['recorded_at'])
        if not (start_dt <= t <= end_dt):
            continue
        payload = json.loads(row['payload_json'] or '{}')
        readback = json.loads(row['readback_json'] or '{}')
        transmission = json.loads(row['transmission_result_json'] or '{}')
        rb_time = parse_ts(readback['observed_at']) if readback.get('observed_at') else None
        timing = transmission.get('timing') or {}
        commands.append({
            'recorded_at': iso(t), 'session_id': row['session_id'],
            'command_type': row['command_type'],
            'proposed_value': payload.get('proposed_value'),
            'readback_value': readback.get('decoded', readback.get('value')),
            'readback_raw_words': readback.get('raw_words'),
            'readback_match': readback.get('match'),
            'readback_observed_at': iso(rb_time) if rb_time else None,
            'raw_request_hex': transmission.get('raw_request_hex'),
            'raw_response_hex': transmission.get('raw_response_hex'),
            'outcome': transmission.get('outcome'),
            'physical_transmission': row['physical_transmission'],
            'gateway_processing_ms': timing.get('gateway_processing_ms'),
            'write_transmission_ack_ms': timing.get('write_transmission_ack_ms'),
            'readback_verified_ms': timing.get('readback_verified_ms'),
        })
    control_events = []
    for row in con.execute(
            'SELECT created_at, session_id, sequence, event_type, payload_json '
            'FROM control_audit_events ORDER BY event_id'):
        t = parse_ts(row['created_at'])
        if not (start_dt <= t <= end_dt):
            continue
        p = json.loads(row['payload_json'] or '{}')
        control_events.append({
            'created_at': iso(t), 'session_id': row['session_id'],
            'sequence': row['sequence'], 'event_type': row['event_type'],
            'summary': p.get('summary'), 'display_label': p.get('display_label'),
        })
    physical_events = []
    for row in con.execute(
            'SELECT created_at, session_id, sequence, event_type, payload_json '
            'FROM physical_audit_events ORDER BY event_id'):
        t = parse_ts(row['created_at'])
        if not (start_dt <= t <= end_dt):
            continue
        p = json.loads(row['payload_json'] or '{}')
        physical_events.append({
            'created_at': iso(t), 'session_id': row['session_id'],
            'sequence': row['sequence'], 'event_type': row['event_type'],
            'summary': p.get('summary'), 'display_label': p.get('display_label'),
        })
    con.close()
    return {
        'available': True, 'sessions': sessions, 'physical_commands': commands,
        'control_events': control_events, 'physical_events': physical_events,
        'event_counts': {
            'control_audit_events': len(control_events),
            'physical_commands': len(commands),
            'physical_audit_events': len(physical_events),
            'control_sessions': len(sessions),
        },
    }


def derive_transition(chronology: dict) -> dict:
    """Locate restoration, new-session apply and prior high-Blo trigger."""
    cmds = chronology.get('physical_commands', [])
    restore = None
    for c in cmds:
        prop = c.get('proposed_value')
        if isinstance(prop, dict) and prop.get('gdes_w') == 0 and prop.get('blo_w') == 0 and prop.get('bup_w') == 0:
            restore = c
            break
    apply = None
    if restore:
        restore_session = restore['session_id']
        for c in cmds:
            prop = c.get('proposed_value')
            if c['session_id'] != restore_session and isinstance(prop, dict) and prop.get('gdes_w') == -100 and prop.get('blo_w') == 100 and prop.get('bup_w') == 400:
                apply = c
                break
    high_blo = None
    trigger_time = parse_ts(apply['recorded_at']) if apply else None
    for c in reversed(cmds):
        prop = c.get('proposed_value')
        if not isinstance(prop, dict):
            continue
        t = parse_ts(c['recorded_at'])
        if trigger_time and t >= trigger_time:
            continue
        if prop.get('blo_w', 0) >= 240:
            high_blo = c
            break
    new_session_cmds = [c for c in cmds if apply and c['session_id'] == apply['session_id']]
    new_session_high = [
        c for c in new_session_cmds
        if isinstance(c.get('proposed_value'), dict) and c['proposed_value'].get('blo_w', 0) >= 240
    ]
    restore_time = parse_ts(restore['readback_observed_at']) if restore and restore.get('readback_observed_at') else (parse_ts(restore['recorded_at']) if restore else None)
    apply_time = parse_ts(apply['readback_observed_at']) if apply and apply.get('readback_observed_at') else (parse_ts(apply['recorded_at']) if apply else None)
    new_session = None
    if apply:
        new_session = next((s for s in chronology.get('sessions', []) if s['session_id'] == apply['session_id']), None)
    old_session = None
    if restore:
        old_session = next((s for s in chronology.get('sessions', []) if s['session_id'] == restore['session_id']), None)
    elapsed = {}
    if restore_time and apply_time:
        elapsed['restore_readback_to_apply_readback_s'] = rnd((apply_time - restore_time).total_seconds(), 3)
    if old_session and old_session.get('finished_at') and new_session and new_session.get('started_at'):
        elapsed['old_session_end_to_new_session_start_s'] = rnd((parse_ts(new_session['started_at']) - parse_ts(old_session['finished_at'])).total_seconds(), 3)
    if restore_time and new_session:
        elapsed['restore_readback_to_new_session_start_s'] = rnd((parse_ts(new_session['started_at']) - restore_time).total_seconds(), 3)
    if high_blo and apply_time:
        elapsed['prior_high_blo_readback_to_new_apply_s'] = rnd((apply_time - parse_ts(high_blo['readback_observed_at'])).total_seconds(), 3)
    return {
        'restore_command': restore,
        'apply_command': apply,
        'last_high_blo_before_apply': high_blo,
        'elapsed': elapsed,
        'new_session_command_count': len(new_session_cmds),
        'new_session_high_blo_command_count': len(new_session_high),
        'new_session_commands_have_high_blo': bool(new_session_high),
        'new_session': new_session,
        'restored_session': old_session,
    }


def load_aux_timeline(bundle: Path) -> dict:
    """Extract mode and Passive schedule readback transitions from aux snapshots."""
    base = find_telemetry_base(bundle)
    if base is None:
        return {'available': False}
    snaps, blocks = {}, {}
    with gzip.open(base / 'auxiliary_snapshots.jsonl.gz', 'rt', encoding='utf-8') as f:
        for line in f:
            row = json.loads(line)
            snaps[row['snapshot_id']] = row
    with gzip.open(base / 'auxiliary_blocks.jsonl.gz', 'rt', encoding='utf-8') as f:
        for line in f:
            row = json.loads(line)
            blocks[row['block_id']] = row
    wanted = {
        'energy_storage_mode', 'passive_scheduling_block', 'passive_setpoints',
        'passive_timeout_group', 'passive_allowed_feed_in',
        'passive_allowed_grid_import', 'battery_current_limits', 'bms_alarms',
        'fault_words_1_18_0405', 'fault_words_19_30',
    }
    rows = {k: [] for k in wanted}
    with gzip.open(base / 'auxiliary_values.jsonl.gz', 'rt', encoding='utf-8') as f:
        for line in f:
            row = json.loads(line)
            blk = blocks.get(row['block_id'])
            if not blk or blk.get('parameter_id') not in wanted:
                continue
            snap = snaps.get(blk.get('snapshot_id'), {})
            t = snap.get('completed_at') or snap.get('started_at')
            if not t:
                continue
            try:
                val = json.loads(row['value_json'])
            except (TypeError, ValueError):
                val = row['value_json']
            clean = val
            if isinstance(val, dict) and 'fields' in val:
                clean = {k: v.get('value') for k, v in val['fields'].items()}
            rows[blk['parameter_id']].append({
                'time_utc': t, 'value': clean,
                'raw_words_json': blk.get('raw_words_json'),
            })
    for k in rows:
        rows[k].sort(key=lambda x: x['time_utc'])
    mode_transitions = []
    prev = object()
    for x in rows['energy_storage_mode']:
        if x['value'] != prev:
            mode_transitions.append({'time_utc': x['time_utc'], 'mode': x['value']})
            prev = x['value']
    schedule_transitions = []
    prev = None
    for x in rows['passive_setpoints']:
        if x['value'] != prev:
            schedule_transitions.append({'time_utc': x['time_utc'], 'value': x['value']})
            prev = x['value']
    mode_values = sorted({str(x['value']) for x in rows['energy_storage_mode']})
    return {
        'available': True,
        'mode_values_observed': mode_values,
        'mode_transitions': mode_transitions,
        'mode_latest': rows['energy_storage_mode'][-1] if rows['energy_storage_mode'] else None,
        'schedule_setpoint_transitions': schedule_transitions,
        'schedule_block_transitions': [
            {'time_utc': x['time_utc'], 'value': x['value'], 'raw_words_json': x['raw_words_json']}
            for x in rows['passive_scheduling_block']
        ],
        'schedule_block_latest': rows['passive_scheduling_block'][-1] if rows['passive_scheduling_block'] else None,
        'timeout_latest': rows['passive_timeout_group'][-1] if rows['passive_timeout_group'] else None,
        'battery_current_limits_latest': rows['battery_current_limits'][-1] if rows['battery_current_limits'] else None,
        'bms_alarms_latest': rows['bms_alarms'][-1] if rows['bms_alarms'] else None,
        'fault_words_latest': {
            'fault_words_1_18_0405': rows['fault_words_1_18_0405'][-1] if rows['fault_words_1_18_0405'] else None,
            'fault_words_19_30': rows['fault_words_19_30'][-1] if rows['fault_words_19_30'] else None,
        },
    }


def compact_window(telemetry, start, end) -> dict:
    wm = window_metrics(telemetry, start, end)
    m = wm.get('metrics', {})
    return {
        'window': wm.get('window'),
        'n_cycles': wm.get('n_cycles'),
        'metrics': {k: m[k] for k in COMPACT_METRICS if k in m},
        'derived': wm.get('derived'),
        'phase_estimates': wm.get('phase_estimates'),
        'energy_wh': wm.get('energy_wh'),
    }


def transition_cycles(telemetry, transition: dict) -> dict:
    """Locate physical battery transition samples relative to audited writes."""
    bat = telemetry.maps.get('battery1_power', {})
    inv = telemetry.maps.get('inverter_active_power_total', {})
    pcc = telemetry.maps.get('pcc_active_power_total', {})
    restore = transition.get('restore_command')
    apply = transition.get('apply_command')
    if not restore or not apply or not bat:
        return {'available': False}
    restore_t = parse_ts(restore['readback_observed_at'] or restore['recorded_at'])
    apply_t = parse_ts(apply['readback_observed_at'] or apply['recorded_at'])
    times = sorted(bat)
    before_restore = [t for t in times if t <= restore_t]
    after_restore = [t for t in times if t > restore_t]
    zero_samples = [t for t in after_restore if t < apply_t and bat[t] == 0.0]
    first_zero = zero_samples[0] if zero_samples else None
    last_tracked_before = before_restore[-1] if before_restore else None
    first_after_restore = after_restore[0] if after_restore else None
    after_apply = [t for t in times if t > apply_t]
    first_after_apply = after_apply[0] if after_apply else None
    first_nonzero_after_apply = next((t for t in after_apply if bat.get(t, 0.0) > 0), None)
    first_100_after_apply = next((t for t in after_apply if bat.get(t) == 100.0), None)
    # The first sample after the restore write can still show the old 100 W
    # state (write-to-measurement latency); define the zero-target idle
    # interval from the first observed zero sample until the new apply.
    idle_start = first_zero if first_zero is not None else restore_t
    idle_times = [t for t in times if idle_start <= t < apply_t]
    idle_power = [bat[t] for t in idle_times]
    idle_inv = [inv[t] for t in idle_times if t in inv]
    idle_pcc = [pcc[t] for t in idle_times if t in pcc]
    return {
        'available': True,
        'restore_readback_utc': iso(restore_t),
        'apply_readback_utc': iso(apply_t),
        'last_tracked_sample_before_restore': {
            'time_utc': iso(last_tracked_before), 'battery_power_w': bat.get(last_tracked_before),
        } if last_tracked_before else None,
        'first_sample_after_restore': {
            'time_utc': iso(first_after_restore),
            'dt_s': rnd((first_after_restore - restore_t).total_seconds(), 3),
            'battery_power_w': bat.get(first_after_restore),
            'inverter_active_power_w': inv.get(first_after_restore),
            'pcc_active_power_w': pcc.get(first_after_restore),
        } if first_after_restore else None,
        'first_zero_battery_after_restore': {
            'time_utc': iso(first_zero),
            'dt_s': rnd((first_zero - restore_t).total_seconds(), 3),
            'battery_power_w': bat.get(first_zero),
            'inverter_active_power_w': inv.get(first_zero),
            'pcc_active_power_w': pcc.get(first_zero),
        } if first_zero else None,
        'first_sample_after_apply': {
            'time_utc': iso(first_after_apply),
            'dt_s': rnd((first_after_apply - apply_t).total_seconds(), 3),
            'battery_power_w': bat.get(first_after_apply),
            'inverter_active_power_w': inv.get(first_after_apply),
            'pcc_active_power_w': pcc.get(first_after_apply),
        } if first_after_apply else None,
        'first_nonzero_battery_after_apply': {
            'time_utc': iso(first_nonzero_after_apply),
            'dt_s': rnd((first_nonzero_after_apply - apply_t).total_seconds(), 3),
            'battery_power_w': bat.get(first_nonzero_after_apply),
            'inverter_active_power_w': inv.get(first_nonzero_after_apply),
            'pcc_active_power_w': pcc.get(first_nonzero_after_apply),
        } if first_nonzero_after_apply else None,
        'first_100w_battery_after_apply': {
            'time_utc': iso(first_100_after_apply),
            'dt_s': rnd((first_100_after_apply - apply_t).total_seconds(), 3),
            'battery_power_w': bat.get(first_100_after_apply),
        } if first_100_after_apply else None,
        'idle_between_restore_and_apply': {
            'definition': 'first observed zero-battery sample after restore through last sample before apply',
            'n_cycles': len(idle_times),
            'span_s': rnd((idle_times[-1] - idle_times[0]).total_seconds(), 3) if len(idle_times) > 1 else 0.0,
            'first_sample_utc': iso(idle_times[0]) if idle_times else None,
            'last_sample_utc': iso(idle_times[-1]) if idle_times else None,
            'battery_power': stat_block(idle_power),
            'all_battery_power_zero': bool(idle_power) and all(v == 0.0 for v in idle_power),
            'inverter_active_power': stat_block(idle_inv),
            'pcc_active_power': stat_block(idle_pcc),
        },
    }



def review_direct_schedule_transitions(db_path: Path, *,
                                       initial_mode: int = 0) -> dict:
    """Review all preserve-audit schedule commands for direct 0/0/0 -> -100/100/400.

    Tracks mode changes and high-Blo commands since the most recent entry into
    Passive mode (mode 3). The function is offline and uses only the audit
    snapshot; it never sends a command.
    """
    if not db_path.exists():
        return {'available': False}
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    rows = []
    for row in con.execute(
            "SELECT recorded_at, session_id, command_type, payload_json "
            "FROM physical_commands WHERE device_id=? ORDER BY recorded_at",
            ('inverter_home',)):
        payload = json.loads(row['payload_json'] or '{}')
        rows.append({
            'time': parse_ts(row['recorded_at']),
            'session_id': row['session_id'],
            'command_type': row['command_type'],
            'proposed': payload.get('proposed_value'),
        })
    con.close()
    mode = initial_mode
    mode3_entry = None
    last_mode_change = None
    high_blo = None
    schedule = (0, 0, 0)
    direct = []
    all_target = []
    mode3_entries = 0
    for row in rows:
        prop = row['proposed']
        if not isinstance(prop, dict):
            continue
        if 'energy_storage_mode' in prop:
            new_mode = prop['energy_storage_mode']
            if new_mode != mode:
                mode = new_mode
                last_mode_change = row['time']
                if mode == 3:
                    mode3_entry = row['time']
                    mode3_entries += 1
                    high_blo = None
                else:
                    mode3_entry = None
                    high_blo = None
            continue
        if 'gdes_w' not in prop:
            continue
        new_schedule = (prop.get('gdes_w'), prop.get('blo_w'), prop.get('bup_w'))
        if new_schedule == (-100, 100, 400):
            item = {
                'time_utc': iso(row['time']),
                'mode': mode,
                'last_mode_change_utc': iso(last_mode_change) if last_mode_change else None,
                'last_mode3_entry_utc': iso(mode3_entry) if mode3_entry else None,
                'previous_schedule': list(schedule),
                'new_schedule': list(new_schedule),
                'preceding_high_blo_since_mode3_entry': (
                    {'time_utc': iso(high_blo['time']), 'blo_w': high_blo['blo_w'],
                     'gdes_w': high_blo['gdes_w'], 'bup_w': high_blo['bup_w']}
                    if high_blo else None),
                'direct_from_zero_schedule': schedule == (0, 0, 0),
            }
            all_target.append(item)
            if schedule == (0, 0, 0):
                direct.append(item)
        if mode == 3 and isinstance(new_schedule[1], int) and new_schedule[1] >= 240:
            high_blo = {
                'time': row['time'], 'blo_w': new_schedule[1],
                'gdes_w': new_schedule[0], 'bup_w': new_schedule[2],
            }
        schedule = new_schedule
    direct_without_high = [x for x in direct if x['preceding_high_blo_since_mode3_entry'] is None]
    target_without_high = [
        x for x in all_target if x['preceding_high_blo_since_mode3_entry'] is None
    ]
    return {
        'available': True,
        'initial_mode_assumption': initial_mode,
        'physical_command_count': len(rows),
        'first_command_utc': iso(rows[0]['time']) if rows else None,
        'last_command_utc': iso(rows[-1]['time']) if rows else None,
        'mode3_entry_count': mode3_entries,
        'direct_zero_schedule_to_target': direct,
        'direct_zero_schedule_to_target_count': len(direct),
        'direct_zero_schedule_to_target_without_prior_high_blo_count': len(direct_without_high),
        'all_target_transitions_count': len(all_target),
        'all_target_transitions': all_target,
        'target_transitions_without_prior_high_blo_since_mode3_entry': target_without_high,
        'target_without_prior_high_blo_count': len(target_without_high),
        'can_distinguish_persistent_activation_from_direct_step': bool(
            direct_without_high) and any(
            x['preceding_high_blo_since_mode3_entry'] is not None for x in direct),
        'interpretation': (
            'Only direct 0/0/0 -> -100/100/400 transitions are compared. '
            'Historical low-branch target schedules began from 0/100/400 or '
            '-50/100/400 and changed another field, so they do not isolate a '
            'direct simultaneous step. A fresh mode-3 entry (no prior high-Blo) '
            'followed by direct 0/0/0 -> -100/100/400 is absent from preserved '
            'evidence.'),
    }

def emonio_snapshot_summary(bundle: Path) -> dict:
    rec_dir = bundle / 'emonio-recording-snapshot'
    csv_path = rec_dir / 'measurements.csv'
    session_path = rec_dir / 'session.json'
    if not csv_path.exists():
        return {'available': False}
    rows = []
    with csv_path.open('r', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            if row.get('record_utc'):
                rows.append(row)
    valid = [r for r in rows if r.get('quality') == 'VALID']
    session = json.loads(session_path.read_text()) if session_path.exists() else {}
    return {
        'available': True,
        'n_rows': len(rows),
        'n_valid': len(valid),
        'first_record_utc': rows[0]['record_utc'] if rows else None,
        'last_record_utc': rows[-1]['record_utc'] if rows else None,
        'session_id': session.get('session_id'),
        'covers_new_reproduction_2115z': bool(
            rows and parse_ts(rows[-1]['record_utc']) >= parse_ts('2026-12-23T21:15:00Z')
        ),
        'note': 'Read-only copy of live Emonio recording directory; no new recording covered the 21:13-21:17 reproduction window.',
    }


def analyze_bundle(bundle: Path, reference_bundle: Path | None = None) -> dict:
    chronology = audit_chronology(bundle / 'audit' / 'control-audit.sqlite')
    transition = derive_transition(chronology)
    direct_history = review_direct_schedule_transitions(
        bundle / 'audit' / 'control-audit.sqlite')
    aux = load_aux_timeline(bundle)
    tel_new = load_telemetry(bundle, 'inverter_home')
    if tel_new is None:
        raise SystemExit(f'telemetry not found under {bundle}')
    tel_ref = load_telemetry(reference_bundle, 'inverter_home') if reference_bundle and reference_bundle.exists() else None
    # Merge maps for continuous windows across reference + new bundles.
    merged = {}
    if tel_ref is not None:
        for k, m in tel_ref.maps.items():
            merged[k] = dict(m)
    for k, m in tel_new.maps.items():
        merged.setdefault(k, {}).update(m)

    class Merged:
        pass
    mt = Merged()
    mt.maps = merged
    mt.series = {k: sorted((t, v, None) for t, v in m.items()) for k, m in merged.items()}
    mt.cycles = []

    windows = {}
    for label, (s, e) in WINDOWS.items():
        source = mt if label.startswith(('reference', 'pre_restore')) and tel_ref is not None else tel_new
        # For the late window use new bundle; for pre_restore also new bundle.
        if label == 'reference_late_2048_2113':
            source = tel_new
        if label == 'pre_restore_tracked':
            source = tel_new
        windows[label] = compact_window(source, s, e)

    cycles = transition_cycles(tel_new, transition)
    # Link the first zero observation delay into elapsed.
    if cycles.get('first_zero_battery_after_restore'):
        transition['elapsed']['restore_readback_to_zero_battery_s'] = cycles['first_zero_battery_after_restore']['dt_s']
    if cycles.get('first_100w_battery_after_apply'):
        transition['elapsed']['apply_readback_to_100w_battery_s'] = cycles['first_100w_battery_after_apply']['dt_s']
    # Quantitative point-to-point delta using equal 120 s windows.
    a = windows['reference_settled_120s']
    b = windows['reproduction_settled_120s']
    delta = {}
    for key in (
        'battery1_power', 'inverter_active_power_total', 'pcc_active_power_total',
        'active_power_load_system_reported', 'dc_bus_voltage', 'battery1_voltage',
        'battery1_current', 'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3',
        'ac_voltage_l1', 'ac_voltage_l2', 'ac_voltage_l3', 'ac_frequency',
    ):
        av = a.get('metrics', {}).get(key, {}).get('mean')
        bv = b.get('metrics', {}).get(key, {}).get('mean')
        if av is not None and bv is not None:
            delta[key] = rnd(bv - av)
    for key in ('battery_vi_w', 'residual_p_bat_plus_inv_minus_pv_w',
                'ac_partition_inv_minus_pcc_minus_0x04af_w'):
        av = a.get('derived', {}).get(key)
        bv = b.get('derived', {}).get(key)
        if av is not None and bv is not None:
            delta[key] = rnd(bv - av)
    for key in ('estimated_apparent_total_va', 'estimated_reactive_magnitude_var', 'estimated_pf_total'):
        av = a.get('phase_estimates', {}).get(key)
        bv = b.get('phase_estimates', {}).get(key)
        if av is not None and bv is not None:
            delta[key] = rnd(bv - av)

    # Assessment of the previous high-Blo activation hypothesis.
    new_cmds = transition['new_session_command_count']
    new_high = transition['new_session_high_blo_command_count']
    schedule_delta = (transition.get('apply_command') or {}).get('proposed_value')
    previous_schedule = (transition.get('restore_command') or {}).get('proposed_value')
    mode_transitions = aux.get('mode_transitions', [])
    mode_around = [x for x in mode_transitions if parse_ts(x['time_utc']) >= parse_ts('2026-12-23T20:20:00Z')]
    latest_mode = (aux.get('mode_latest') or {}).get('value')
    conclusion = {
        'restoration_mode_unchanged': len(mode_around) == 0 and str(latest_mode) == '3',
        'mode_between_sessions': str(latest_mode) if len(mode_around) == 0 else None,
        'zero_schedule_battery_power_all_zero': bool(cycles.get('idle_between_restore_and_apply', {}).get('all_battery_power_zero')),
        'idle_battery_power_cycle_count': cycles.get('idle_between_restore_and_apply', {}).get('n_cycles'),
        'new_session_physical_command_count': new_cmds,
        'new_session_high_blo_command_count': new_high,
        'direct_restore_to_apply_schedule': {
            'from': previous_schedule, 'to': schedule_delta,
        },
        'prior_high_blo_to_new_apply_s': transition['elapsed'].get('prior_high_blo_readback_to_new_apply_s'),
        'restore_to_apply_s': transition['elapsed'].get('restore_readback_to_apply_readback_s'),
        'zero_target_interval_battery_cycles': cycles.get('idle_between_restore_and_apply', {}).get('n_cycles'),
        'battery_returned_to_zero_power_state': bool(cycles.get('idle_between_restore_and_apply', {}).get('all_battery_power_zero')),
        'battery_restored_to_100w_after_apply': bool(cycles.get('first_100w_battery_after_apply')),
        'software_session_changed': bool(
            transition.get('restored_session') and transition.get('new_session')
            and transition['restored_session']['session_id'] != transition['new_session']['session_id']
        ),
        'physical_mode_changed_between_sessions': bool(mode_around),
    }
    return {
        'contract': CONTRACT,
        'read_only': True,
        'physical_control': False,
        'generated_at': iso(datetime.now(timezone.utc)),
        'evidence': {
            'bundle': bundle.name,
            'bundle_manifest': verify_bundle_manifest(bundle),
            'reference_bundle': reference_bundle.name if reference_bundle and reference_bundle.exists() else None,
            'reference_manifest': verify_bundle_manifest(reference_bundle) if reference_bundle and reference_bundle.exists() else None,
        },
        'audit_chronology': chronology,
        'transition': transition,
        'transition_cycles': cycles,
        'auxiliary_timeline': aux,
        'windows': windows,
        'equal_120s_delta_reproduction_minus_reference': delta,
        'direct_schedule_history_review': direct_history,
        'emonio_snapshot': emonio_snapshot_summary(bundle),
        'assessment': conclusion,
    }


def write_outputs(result: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'summary.json').write_text(json.dumps(result, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    # Command chronology CSV
    with (out_dir / 'command_chronology.csv').open('w', newline='', encoding='utf-8') as f:
        fields = [
            'recorded_at', 'session_id', 'command_type', 'proposed_gdes_w',
            'proposed_blo_w', 'proposed_bup_w', 'readback_raw_words',
            'readback_match', 'readback_observed_at', 'raw_request_hex',
            'raw_response_hex', 'outcome', 'physical_transmission',
            'gateway_processing_ms',
        ]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for c in result['audit_chronology'].get('physical_commands', []):
            p = c.get('proposed_value') if isinstance(c.get('proposed_value'), dict) else {}
            w.writerow({
                **{k: c.get(k) for k in fields if k in c},
                'proposed_gdes_w': p.get('gdes_w'), 'proposed_blo_w': p.get('blo_w'),
                'proposed_bup_w': p.get('bup_w'),
            })
    # Window metrics CSV (selected means)
    with (out_dir / 'operating_points.csv').open('w', newline='', encoding='utf-8') as f:
        fields = [
            'window', 'n_cycles', 'span_s', 'first_sample_utc', 'last_sample_utc',
            'battery_power_w', 'battery_vi_w', 'inverter_active_power_w',
            'pcc_active_power_raw_w', 'pcc_import_w', 'system_load_0x04af_w',
            'dc_bus_voltage_v', 'battery_voltage_v', 'battery_current_a',
            'battery_temperature_c', 'battery_soc_pct', 'ac_voltage_l1_v',
            'ac_voltage_l2_v', 'ac_voltage_l3_v', 'ac_frequency_hz',
            'pcc_current_l1_a', 'pcc_current_l2_a', 'pcc_current_l3_a',
            'inverter_current_l1_a', 'inverter_current_l2_a', 'inverter_current_l3_a',
            'estimated_apparent_total_va', 'estimated_reactive_magnitude_var',
            'estimated_pf_total', 'residual_p_w', 'ac_partition_residual_w',
            'pv1_power_w', 'pv2_power_w',
        ]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for label, row in result['windows'].items():
            m = row.get('metrics', {})
            d = row.get('derived', {})
            pe = row.get('phase_estimates', {})
            win = row.get('window') or {}
            def mean(k):
                return m.get(k, {}).get('mean')
            w.writerow({
                'window': label, 'n_cycles': row.get('n_cycles'),
                'span_s': win.get('span_s'), 'first_sample_utc': win.get('first_sample_utc'),
                'last_sample_utc': win.get('last_sample_utc'),
                'battery_power_w': mean('battery1_power'),
                'battery_vi_w': d.get('battery_vi_w'),
                'inverter_active_power_w': mean('inverter_active_power_total'),
                'pcc_active_power_raw_w': mean('pcc_active_power_total'),
                'pcc_import_w': d.get('pcc_import_w_under_preserved_convention'),
                'system_load_0x04af_w': mean('active_power_load_system_reported'),
                'dc_bus_voltage_v': mean('dc_bus_voltage'),
                'battery_voltage_v': mean('battery1_voltage'),
                'battery_current_a': mean('battery1_current'),
                'battery_temperature_c': mean('battery1_temperature'),
                'battery_soc_pct': mean('battery1_soc'),
                'ac_voltage_l1_v': mean('ac_voltage_l1'),
                'ac_voltage_l2_v': mean('ac_voltage_l2'),
                'ac_voltage_l3_v': mean('ac_voltage_l3'),
                'ac_frequency_hz': mean('ac_frequency'),
                'pcc_current_l1_a': mean('pcc_current_l1'),
                'pcc_current_l2_a': mean('pcc_current_l2'),
                'pcc_current_l3_a': mean('pcc_current_l3'),
                'inverter_current_l1_a': mean('inverter_current_l1'),
                'inverter_current_l2_a': mean('inverter_current_l2'),
                'inverter_current_l3_a': mean('inverter_current_l3'),
                'estimated_apparent_total_va': pe.get('estimated_apparent_total_va'),
                'estimated_reactive_magnitude_var': pe.get('estimated_reactive_magnitude_var'),
                'estimated_pf_total': pe.get('estimated_pf_total'),
                'residual_p_w': d.get('residual_p_bat_plus_inv_minus_pv_w'),
                'ac_partition_residual_w': d.get('ac_partition_inv_minus_pcc_minus_0x04af_w'),
                'pv1_power_w': mean('pv1_power'),
                'pv2_power_w': mean('pv2_power'),
            })


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evidence-root', default=str(repo_root / '.private-evidence'))
    ap.add_argument('--bundle', default=DEFAULT_BUNDLE)
    ap.add_argument('--reference-bundle', default=DEFAULT_REFERENCE)
    ap.add_argument('--output-dir', default=None)
    args = ap.parse_args()
    root = Path(args.evidence_root)
    bundle = root / args.bundle
    reference = root / args.reference_bundle if args.reference_bundle else None
    out_dir = Path(args.output_dir) if args.output_dir else (
        root / 'research-analysis-output' / 'ari-reproduction-20261223')
    result = analyze_bundle(bundle, reference)
    write_outputs(result, out_dir)
    print(json.dumps({
        'output_dir': str(out_dir),
        'assessment': result['assessment'],
        'elapsed': result['transition']['elapsed'],
        'emonio_snapshot': result['emonio_snapshot'],
        'reference_120s_battery_w': result['windows']['reference_settled_120s'].get('metrics', {}).get('battery1_power', {}).get('mean'),
        'reproduction_120s_battery_w': result['windows']['reproduction_settled_120s'].get('metrics', {}).get('battery1_power', {}).get('mean'),
    }, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
