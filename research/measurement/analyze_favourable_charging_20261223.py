#!/usr/bin/env python3
"""Read-only analysis of the 2026-12-23 ~20:31 UTC ARI favourable charging case.

Consumes preserved private JSONL/SQLite/CSV evidence only. No device, gateway,
production service, database write, network or configuration access. Raw
evidence stays outside Git; this script writes sanitized summary JSON/CSV to an
explicit output directory.

The analyzer covers:
* the preserved observation bundle (settled SOFAR telemetry, auxiliary
  mode/schedule/diagnostics snapshots, control-audit chronology, communication
  quality and the independent Emonio P3 recording snapshot);
* the preserved 15:00-19:45 UTC context bundle (external DC/PV1 reported
  transition and zero-PV tracking/low-branch comparisons);
* all preserved 2026-12-22 zero-PV Passive -100/100/400 intervals from the
  latest-manual bundles;
* selected earlier preserved ARI/Labor charging reference windows.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import sqlite3
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

CONTRACT = 'ari_favourable_charging_observation_20261223_v1'

SHARED_MEASUREMENT_NAMES = {
    'battery1_power', 'battery1_voltage', 'battery1_current', 'battery1_soc',
    'battery1_soh', 'battery1_temperature', 'inverter_active_power_total',
    'inverter_active_power_l1', 'inverter_active_power_l2',
    'inverter_active_power_l3', 'inverter_current_l1', 'inverter_current_l2',
    'inverter_current_l3', 'inverter_reactive_power_total',
    'inverter_apparent_power_total_reported', 'inverter_operating_state',
    'inverter_power_factor_l1_candidate', 'pcc_active_power_total',
    'pcc_active_power_l1', 'pcc_active_power_l2', 'pcc_active_power_l3',
    'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3',
    'pcc_reactive_power_total', 'pcc_apparent_power_total_reported',
    'pcc_power_factor_l1', 'power_factor_total_reported', 'ac_voltage_l1',
    'ac_voltage_l2', 'ac_voltage_l3', 'ac_frequency',
    'active_power_load_system_reported', 'active_power_external_generation_reported',
    'load_active_power_total', 'load_active_power_l1', 'load_active_power_l2',
    'load_active_power_l3', 'pv1_power', 'pv1_voltage', 'pv1_current',
    'pv2_power', 'pv2_voltage', 'pv2_current', 'dc_bus_voltage',
}

# Operator-observed Emonio P3 snapshot at approximately 20:31 UTC. This is
# external/operator evidence retained separately from raw local telemetry.
OPERATOR_EMONIO_2031Z = {
    'time_context': '2026-12-23T20:31Z (approximate, operator-supplied)',
    'total_active_w': 18.8642,
    'total_reactive_var': -8701.7881,
    'total_apparent_va': 8701.8438,
    'total_power_factor': 0.0022,
    'l1_active_w': 10.7795,
    'l1_current_a': 12.9875,
    'l2_active_w': -5.3898,
    'l2_current_a': 12.8081,
    'l3_active_w': 13.4744,
    'l3_current_a': 12.8741,
    'sofar_pcc_raw_w': -170.0,
    'sofar_pcc_import_w_under_preserved_convention': 170.0,
    'sofar_battery_charge_w': 100.0,
    'sofar_inverter_ac_w': -90.0,
    'sofar_reported_dc_input_w': 0.0,
    'sofar_mode': 3,
    'sofar_gdes_w': -100.0,
    'sofar_blo_w': 100.0,
    'sofar_bup_w': 400.0,
    'external_dc_supply_physical_state': 'requires operator confirmation; reported DC input preserved separately as 0 W',
}

SELECTED_COMPARISON_WINDOWS = {
    'dec19_s1_0_50_400_low_branch': {
        'bundle': 'experiment-20261219T102453Z-production-snapshot',
        'kind': 'decoded_csv', 'device': 'inverter_home',
        'start': '2026-12-19T08:52:31+00:00', 'end': '2026-12-19T08:59:56+00:00',
        'mode': 3, 'schedule': '0/50/400', 'context': 'zero PV; pre-trigger low branch',
    },
    'dec19_s2_0_100_400_low_branch': {
        'bundle': 'experiment-20261219T102453Z-production-snapshot',
        'kind': 'decoded_csv', 'device': 'inverter_home',
        'start': '2026-12-19T09:02:02+00:00', 'end': '2026-12-19T09:07:23+00:00',
        'mode': 3, 'schedule': '0/100/400', 'context': 'zero PV; pre-trigger low branch',
    },
    'dec19_l12_0_50_400_tracked': {
        'bundle': 'experiment-20261219T102453Z-production-snapshot',
        'kind': 'decoded_csv', 'device': 'inverter_home',
        'start': '2026-12-19T10:14:01+00:00', 'end': '2026-12-19T10:25:13+00:00',
        'mode': 3, 'schedule': '0/50/400', 'context': 'zero PV; post-trigger 1:1 tracking',
    },
    'dec19_pv_supported_0_100_400': {
        'bundle': 'experiment-20261219T144857Z-state-dependent-passive',
        'kind': 'decoded_csv', 'device': 'inverter_home',
        'start': '2026-12-19T15:00:00+00:00', 'end': '2026-12-19T15:02:15+00:00',
        'mode': 3, 'schedule': '0/100/400', 'context': 'PV-supported (~181 W reported PV1); not zero-PV',
    },
    'dec21_labor_0_50_400': {
        'bundle': 'experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z',
        'kind': 'jsonl', 'device': 'inverter_lab',
        'start': '2026-12-21T20:22:49+00:00', 'end': '2026-12-21T20:26:22+00:00',
        'mode': 3, 'schedule': '0/50/400', 'context': 'Labor reference; zero PV',
    },
    'dec22_original_100w': {
        'bundle': 'ari-live-operating-point-20261222T150530Z-followup',
        'kind': 'jsonl', 'device': 'inverter_home',
        'start': '2026-12-22T14:55:37+00:00', 'end': '2026-12-22T15:02:45+00:00',
        'mode': 3, 'schedule': '-100/100/400', 'context': 'zero PV; post high-Blo=350 trigger',
    },
    'dec22_preset_100w': {
        'bundle': 'ari-preset-physical-execution-20261222T153458Z',
        'kind': 'jsonl', 'device': 'inverter_home',
        'start': '2026-12-22T15:31:40+00:00', 'end': '2026-12-22T15:33:41+00:00',
        'mode': 3, 'schedule': '-100/100/400', 'context': 'zero PV; post 350->150 trigger sequence',
    },
    'dec22_supplemental_100w_gdes_minus100': {
        'bundle': 'ari-supplemental-window-20261222T150000Z-151600Z-20261222T153631Z',
        'kind': 'jsonl', 'device': 'inverter_home',
        'start': '2026-12-22T15:09:54+00:00', 'end': '2026-12-22T15:10:27+00:00',
        'mode': 3, 'schedule': '-100/100/400', 'context': 'zero PV; post 338/304 W triggers',
    },
    'dec23_dc_supported_passive_0_200_400': {
        'bundle': 'ari-dc-supported-20261223T1635Z-1645Z',
        'kind': 'jsonl', 'device': 'inverter_home',
        'start': '2026-12-23T16:35:00+00:00', 'end': '2026-12-23T16:45:00+00:00',
        'mode': 3, 'schedule': '0/200/400', 'context': 'external DC reported PV1 ~188 W',
    },
    'dec23_dc_supported_selfuse_postrestore': {
        'bundle': 'ari-dc-supported-selfuse-postrestore-20261223T1649Z-1657Z',
        'kind': 'jsonl', 'device': 'inverter_home',
        'start': '2026-12-23T16:49:05+00:00', 'end': '2026-12-23T16:56:46+00:00',
        'mode': 0, 'schedule': '0/0/0', 'context': 'external DC reported PV1 ~193 W; Self-use',
    },
}

CONTEXT_WINDOWS = [
    ('dec23_17_17_36_0_100_400_low', '2026-12-23T17:17:38+00:00', '2026-12-23T17:18:09+00:00', 'zero PV; mode3 low branch before trigger'),
    ('dec23_17_18_10_0_150_400_low', '2026-12-23T17:18:12+00:00', '2026-12-23T17:18:22+00:00', 'zero PV; Blo=150 does not trigger'),
    ('dec23_17_18_23_0_250_400_trigger', '2026-12-23T17:18:25+00:00', '2026-12-23T17:18:36+00:00', 'zero PV; Blo=250 trigger transient'),
    ('dec23_17_18_37_0_100_400_tracked', '2026-12-23T17:18:39+00:00', '2026-12-23T17:19:33+00:00', 'zero PV; post-trigger tracked 100 W'),
    ('dec23_17_19_34_0_50_400_tracked', '2026-12-23T17:19:36+00:00', '2026-12-23T17:20:41+00:00', 'zero PV; post-trigger tracked 50 W'),
    ('dec23_17_21_00_0_50_400_low_after_mode4', '2026-12-23T17:21:00+00:00', '2026-12-23T17:21:45+00:00', 'zero PV; low branch after mode4/mode3 transition'),
    ('dec23_17_24_22_0_100_400_tracked', '2026-12-23T17:24:24+00:00', '2026-12-23T17:24:53+00:00', 'zero PV; tracked 100 W in mode3'),
    ('dec23_17_24_54_0_50_400_tracked', '2026-12-23T17:24:56+00:00', '2026-12-23T17:25:05+00:00', 'zero PV; tracked 50 W'),
    ('dec23_17_25_06_0_300_400_tracked', '2026-12-23T17:25:08+00:00', '2026-12-23T17:25:17+00:00', 'zero PV; tracked 300 W'),
    ('dec23_17_25_18_0_150_400_tracked', '2026-12-23T17:25:20+00:00', '2026-12-23T17:25:35+00:00', 'zero PV; tracked 150 W'),
    ('dec23_17_25_43_0_150_400_low_after_mode4', '2026-12-23T17:25:45+00:00', '2026-12-23T17:26:20+00:00', 'zero PV; low branch after mode0/4/3 transition'),
]


class Telemetry:
    """Loaded telemetry slices keyed by measurement name -> sorted (ts, value)."""

    def __init__(self, series, cycles):
        self.series = {k: sorted(v, key=lambda x: x[0]) for k, v in series.items()}
        self.maps = {k: {t: val for t, val, _ in v} for k, v in self.series.items()}
        self.cycles = cycles


def parse_ts(value) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value)
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def rnd(value, digits=4):
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return round(value, digits)


def find_telemetry_base(bundle: Path) -> Path | None:
    for candidate in (bundle / 'telemetry', bundle / 'ari', bundle):
        if (candidate / 'cycles.jsonl.gz').exists() and (candidate / 'measurements.jsonl.gz').exists():
            return candidate
    return None


def load_telemetry(bundle: Path, device: str = 'inverter_home',
                   wanted_names: set[str] | None = None) -> Telemetry | None:
    base = find_telemetry_base(bundle)
    if base is None:
        return None
    wanted = wanted_names if wanted_names is not None else SHARED_MEASUREMENT_NAMES
    cycles = {}
    cycle_meta = []
    with gzip.open(base / 'cycles.jsonl.gz', 'rt', encoding='utf-8') as fh:
        for line in fh:
            row = json.loads(line)
            if row.get('device_id') != device:
                continue
            cycle_id = row.get('cycle_id')
            if not cycle_id or not row.get('started_at'):
                continue
            t = parse_ts(row['started_at'])
            cycles[cycle_id] = t
            cycle_meta.append({
                'cycle_id': cycle_id, 'started_at': iso(t),
                'outcome': row.get('communication_outcome'),
                'overrun': row.get('overrun'),
            })
    series = {}
    with gzip.open(base / 'measurements.jsonl.gz', 'rt', encoding='utf-8') as fh:
        for line in fh:
            row = json.loads(line)
            if row.get('device_id') != device:
                continue
            name = row.get('name')
            if name not in wanted:
                continue
            t = cycles.get(row.get('cycle_id'))
            if t is None:
                continue
            value = row.get('value')
            if value is None:
                continue
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            series.setdefault(name, []).append((t, value, row.get('raw_words_json')))
    return Telemetry(series, cycle_meta)


def load_decoded_csv(path: Path, device: str, wanted_names: set[str] | None = None) -> Telemetry | None:
    if not path.exists():
        return None
    wanted = wanted_names if wanted_names is not None else SHARED_MEASUREMENT_NAMES
    series = {}
    op = gzip.open(path, 'rt', encoding='utf-8') if path.suffix == '.gz' else path.open('rt', encoding='utf-8')
    with op as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if row.get('device_id') != device:
                continue
            name = row.get('name')
            if name not in wanted:
                continue
            try:
                t = parse_ts(row['cycle_started_at'])
                value = float(row['value'])
            except (KeyError, TypeError, ValueError):
                continue
            series.setdefault(name, []).append((t, value, row.get('original_register_words')))
    return Telemetry(series, [])


def series_window(series: dict, name: str, start: datetime, end: datetime) -> dict[datetime, float]:
    return {t: v for t, v in series.get(name, {}).items() if start <= t <= end}


def stat_block(values: list[float]) -> dict:
    if not values:
        return {'n': 0, 'mean': None, 'median': None, 'min': None, 'max': None}
    return {
        'n': len(values),
        'mean': rnd(statistics.mean(values)),
        'median': rnd(statistics.median(values)),
        'min': rnd(min(values)),
        'max': rnd(max(values)),
    }


def phase_estimates(telemetry: Telemetry, start: datetime, end: datetime) -> dict:
    """Per-cycle calculated S/PF/Q from SOFAR-reported V, I and P fields."""
    maps = telemetry.maps
    phases = []
    for ph in ('1', '2', '3'):
        phases.append((maps.get('ac_voltage_l' + ph, {}),
                       maps.get('pcc_current_l' + ph, {}),
                       maps.get('pcc_active_power_l' + ph, {})))
    total_p = maps.get('pcc_active_power_total', {})
    common = None
    for vm, im, pm in phases:
        keys = {t for t in vm if start <= t <= end and t in im and t in pm}
        common = keys if common is None else common & keys
    common = common or set()
    s_phase = {1: [], 2: [], 3: []}
    s_total = []
    q_total = []
    p_total = []
    pf_phase = {1: [], 2: [], 3: []}
    for t in sorted(common):
        p = total_p.get(t, sum(phases[i][2].get(t, 0.0) for i in range(3)))
        s_sum = 0.0
        for idx, (vm, im, pm) in enumerate(phases, start=1):
            s = vm[t] * im[t]
            s_phase[idx].append(s)
            s_sum += s
            pf_phase[idx].append(pm[t] / s if s else 0.0)
        s_total.append(s_sum)
        p_total.append(p)
        q_total.append(math.sqrt(max(s_sum * s_sum - p * p, 0.0)))
    total_s = statistics.mean(s_total) if s_total else None
    total_p_mean = statistics.mean(p_total) if p_total else None
    return {
        'n': len(common),
        'per_phase_estimated_apparent_va': {f'l{i}': rnd(statistics.mean(s_phase[i])) if s_phase[i] else None for i in (1, 2, 3)},
        'per_phase_estimated_pf': {f'l{i}': rnd(statistics.mean(pf_phase[i])) if pf_phase[i] else None for i in (1, 2, 3)},
        'estimated_apparent_total_va': rnd(total_s),
        'estimated_reactive_magnitude_var': rnd(statistics.mean(q_total)) if q_total else None,
        'estimated_pf_total': rnd(abs(total_p_mean) / total_s) if total_s and total_p_mean is not None else None,
    }


def window_metrics(telemetry: Telemetry, start, end) -> dict:
    start = parse_ts(start) if not isinstance(start, datetime) else start
    end = parse_ts(end) if not isinstance(end, datetime) else end
    maps = telemetry.maps
    names = [
        'battery1_power', 'battery1_voltage', 'battery1_current',
        'battery1_soc', 'battery1_soh', 'battery1_temperature',
        'inverter_active_power_total', 'inverter_active_power_l1',
        'inverter_active_power_l2', 'inverter_active_power_l3',
        'inverter_current_l1', 'inverter_current_l2', 'inverter_current_l3',
        'pcc_active_power_total', 'pcc_active_power_l1', 'pcc_active_power_l2',
        'pcc_active_power_l3', 'pcc_current_l1', 'pcc_current_l2',
        'pcc_current_l3', 'ac_voltage_l1', 'ac_voltage_l2', 'ac_voltage_l3',
        'ac_frequency', 'active_power_load_system_reported',
        'load_active_power_total', 'load_active_power_l1', 'load_active_power_l2',
        'load_active_power_l3', 'pv1_power', 'pv1_voltage', 'pv1_current',
        'pv2_power', 'pv2_voltage', 'pv2_current', 'dc_bus_voltage',
        'inverter_reactive_power_total', 'pcc_reactive_power_total',
        'pcc_apparent_power_total_reported', 'power_factor_total_reported',
    ]
    stats = {}
    for name in names:
        vals = [v for t, v in maps.get(name, {}).items() if start <= t <= end]
        if vals:
            stats[name] = stat_block(vals)
    bat_ts = sorted(t for t in maps.get('battery1_power', {}) if start <= t <= end)
    if not bat_ts:
        return {'window': {'start_utc': iso(start), 'end_utc': iso(end)},
                'n_cycles': 0, 'metrics': stats}
    first_t, last_t = bat_ts[0], bat_ts[-1]
    span_s = (last_t - first_t).total_seconds()
    bat = maps.get('battery1_power', {})
    inv = maps.get('inverter_active_power_total', {})
    pcc = maps.get('pcc_active_power_total', {})
    pv1 = maps.get('pv1_power', {})
    pv2 = maps.get('pv2_power', {})
    load_sys = maps.get('active_power_load_system_reported', {})
    load_tot = maps.get('load_active_power_total', {})
    volt = maps.get('battery1_voltage', {})
    curr = maps.get('battery1_current', {})
    residual_p = []
    battery_vi = []
    battery_vi_residual = []
    ac_partition = []
    for t in bat_ts:
        pv = pv1.get(t, 0.0) + pv2.get(t, 0.0)
        if t in inv and t in pcc:
            residual_p.append(bat[t] + inv[t] - pv)
        if t in inv:
            battery_vi_residual.append(volt.get(t, float('nan')) * curr.get(t, float('nan')) + inv[t] - pv)
        if t in volt and t in curr:
            vi = volt[t] * curr[t]
            if not math.isnan(vi):
                battery_vi.append(vi)
        if t in inv and t in pcc and t in load_sys:
            ac_partition.append(inv[t] - pcc[t] - load_sys[t])
    derived = {
        'battery_vi_w': rnd(statistics.mean(battery_vi)) if battery_vi else None,
        'residual_p_bat_plus_inv_minus_pv_w': rnd(statistics.mean(residual_p)) if residual_p else None,
        'battery_vi_plus_inv_minus_pv_w': rnd(statistics.mean(battery_vi_residual)) if battery_vi_residual else None,
        'ac_partition_inv_minus_pcc_minus_0x04af_w': rnd(statistics.mean(ac_partition)) if ac_partition else None,
        'pcc_import_w_under_preserved_convention': rnd(-statistics.mean([pcc[t] for t in bat_ts if t in pcc]))
        if any(t in pcc for t in bat_ts) else None,
    }
    phase_est = phase_estimates(telemetry, start, end)
    energy = {}
    for name in ('battery1_power', 'inverter_active_power_total', 'pcc_active_power_total',
                 'active_power_load_system_reported', 'load_active_power_total', 'pv1_power'):
        vals = [v for t, v in maps.get(name, {}).items() if start <= t <= end]
        if vals:
            mean = statistics.mean(vals)
            energy[name] = {'mean_w': rnd(mean), 'energy_wh_rectangular_over_span': rnd(mean * span_s / 3600.0)}
    return {
        'window': {
            'start_utc': iso(start), 'end_utc': iso(end),
            'first_sample_utc': iso(first_t), 'last_sample_utc': iso(last_t),
            'span_s': rnd(span_s, 3),
        },
        'n_cycles': len(bat_ts),
        'metrics': stats,
        'derived': derived,
        'phase_estimates': phase_est,
        'energy_wh': energy,
    }


def verify_bundle_manifest(bundle: Path) -> dict:
    result = {'bundle_name': bundle.name, 'present': bundle.exists()}
    sha_path = bundle / 'SHA256SUMS'
    manifest_path = bundle / 'manifest.json'
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        result['manifest_contract'] = manifest.get('contract')
        result['row_counts'] = manifest.get('row_counts')
        result['time_window_utc'] = manifest.get('time_window_utc')
    if sha_path.exists():
        checked = 0
        failures = []
        for line in sha_path.read_text().splitlines():
            if not line.strip():
                continue
            digest, rel = line.split('  ', 1)
            path = bundle / rel
            if not path.exists():
                failures.append(f'missing:{rel}')
                continue
            h = hashlib.sha256()
            with path.open('rb') as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b''):
                    h.update(chunk)
            if h.hexdigest() != digest:
                failures.append(f'hash:{rel}')
            checked += 1
        result['sha256_entries_checked'] = checked
        result['sha256_failures'] = failures
        result['sha256_verified'] = not failures
    return result


def load_aux_evidence(bundle: Path, end_utc: datetime) -> dict:
    base = find_telemetry_base(bundle)
    if base is None:
        return {}
    snaps = {}
    with gzip.open(base / 'auxiliary_snapshots.jsonl.gz', 'rt', encoding='utf-8') as fh:
        for line in fh:
            row = json.loads(line)
            snaps[row['snapshot_id']] = row
    blocks = {}
    with gzip.open(base / 'auxiliary_blocks.jsonl.gz', 'rt', encoding='utf-8') as fh:
        for line in fh:
            row = json.loads(line)
            blocks[row['block_id']] = row
    wanted_params = {
        'energy_storage_mode', 'passive_setpoints', 'passive_scheduling_block',
        'passive_timeout_group', 'passive_allowed_feed_in', 'passive_allowed_grid_import',
        'pcc_measurement_source_mode', 'ct_ratio', 'battery_current_limits',
        'battery_configured_limits', 'bms_realtime', 'bms_alarms', 'bms_version',
        'fault_words_1_18_0405', 'fault_words_19_30', 'internal_a', 'internal_b',
        'energy_statistics', 'remote_on_off_control', 'remote_control_mask',
        'inverter_clock', 'runtime',
    }
    transitions = []
    mode_changes = []
    latest = {}
    previous = {}
    with gzip.open(base / 'auxiliary_values.jsonl.gz', 'rt', encoding='utf-8') as fh:
        for line in fh:
            row = json.loads(line)
            blk = blocks.get(row['block_id'])
            if not blk:
                continue
            pid = blk.get('parameter_id')
            if pid not in wanted_params:
                continue
            snap = snaps.get(blk.get('snapshot_id'), {})
            t_text = snap.get('completed_at') or snap.get('started_at')
            if not t_text:
                continue
            t = parse_ts(t_text)
            value = row.get('value_json')
            try:
                parsed = json.loads(value) if isinstance(value, str) else value
            except (TypeError, ValueError):
                parsed = value
            if pid == 'energy_storage_mode':
                clean = parsed if not isinstance(parsed, dict) else parsed.get('value')
                if previous.get(pid) != clean:
                    mode_changes.append({'time_utc': iso(t), 'mode': clean})
                    if parse_ts('2026-12-23T19:45:00+00:00') <= t <= end_utc:
                        transitions.append({'time_utc': iso(t), 'parameter': pid, 'value': clean})
                    previous[pid] = clean
            elif pid in ('passive_setpoints', 'passive_scheduling_block'):
                if isinstance(parsed, dict) and 'fields' in parsed:
                    fields = parsed['fields']
                    clean = {
                        'gdes_w': fields.get('passive_manual_gdes', {}).get('value'),
                        'blo_w': fields.get('passive_battery_min', {}).get('value'),
                        'bup_w': fields.get('passive_battery_max', {}).get('value'),
                    }
                else:
                    clean = parsed
                if previous.get(pid) != clean:
                    if parse_ts('2026-12-23T19:45:00+00:00') <= t <= end_utc:
                        transitions.append({'time_utc': iso(t), 'parameter': pid, 'value': clean})
                    previous[pid] = clean
            if t <= end_utc:
                latest[pid] = {
                    'time_utc': iso(t),
                    'raw_words_json': blk.get('raw_words_json'),
                    'value': parsed,
                }
    # Compact key diagnostics from the latest blocks before observation end.
    diag = {}
    for key in ('energy_storage_mode', 'passive_setpoints', 'passive_scheduling_block',
                'passive_timeout_group', 'passive_allowed_feed_in', 'passive_allowed_grid_import',
                'pcc_measurement_source_mode', 'ct_ratio', 'battery_current_limits',
                'battery_configured_limits', 'bms_realtime', 'bms_alarms', 'fault_words_1_18_0405',
                'fault_words_19_30', 'internal_a', 'internal_b', 'energy_statistics',
                'remote_on_off_control', 'remote_control_mask', 'inverter_clock', 'runtime'):
        item = latest.get(key)
        if not item:
            continue
        val = item['value']
        summary = {'time_utc': item['time_utc'], 'raw_words_json': item['raw_words_json']}
        if isinstance(val, dict) and 'fields' in val:
            fields = val['fields']
            if key.startswith('fault_words'):
                summary['active'] = val.get('faults', {}).get('active')
                summary['unknown_active'] = val.get('faults', {}).get('unknown_active')
                summary['field_values'] = {k: fields[k].get('value') for k in fields}
            else:
                summary['field_values'] = {
                    k: {'value': fields[k].get('value'), 'unit': fields[k].get('unit'),
                        'raw_words': fields[k].get('raw_words')}
                    for k in fields
                }
        else:
            summary['value'] = val
        diag[key] = summary
    return {'transitions_19_45_to_end': transitions, 'latest_diagnostics_before_end': diag,
            'mode_changes_day': mode_changes}


def load_audit_commands(bundle: Path, start: datetime, end: datetime) -> dict:
    db_path = bundle / 'audit' / 'control-audit.sqlite'
    if not db_path.exists():
        return {'available': False}
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    commands = []
    for row in con.execute(
            'SELECT session_id, recorded_at, command_type, payload_json, readback_json, '
            'execution_classification FROM physical_commands WHERE device_id=? ORDER BY recorded_at',
            ('inverter_home',)):
        t = parse_ts(row['recorded_at'])
        if not (start <= t <= end):
            continue
        payload = json.loads(row['payload_json'] or '{}')
        readback = json.loads(row['readback_json'] or '{}')
        commands.append({
            'time_utc': iso(t),
            'session_id': row['session_id'],
            'command_type': row['command_type'],
            'proposed_value': payload.get('proposed_value'),
            'readback_value': readback.get('decoded', readback.get('value')),
            'readback_raw_words': readback.get('raw_words'),
            'readback_match': readback.get('match'),
            'execution_classification': row['execution_classification'],
        })
    sessions = []
    for row in con.execute('SELECT session_id, started_at, finished_at, status, physical_transmission '
                           'FROM control_sessions WHERE device_id=? ORDER BY started_at', ('inverter_home',)):
        t = parse_ts(row['started_at'])
        if start <= t <= end or (row['finished_at'] and start <= parse_ts(row['finished_at']) <= end):
            sessions.append({k: row[k] for k in row.keys()})
    event_counts = {}
    for tbl in ('control_audit_events', 'physical_audit_events'):
        event_counts[tbl] = con.execute(
            f"SELECT count(*) FROM {tbl} WHERE created_at>=? AND created_at<=?",
            (iso(start), iso(end))).fetchone()[0]
    con.close()
    return {'available': True, 'commands': commands, 'sessions': sessions,
            'audit_event_counts': event_counts}


def communication_quality(bundle: Path, start: datetime, end: datetime) -> dict:
    base = find_telemetry_base(bundle)
    if base is None:
        return {}
    outcomes = Counter()
    gaps = []
    times = []
    with gzip.open(base / 'cycles.jsonl.gz', 'rt', encoding='utf-8') as fh:
        for line in fh:
            row = json.loads(line)
            if row.get('device_id') != 'inverter_home' or not row.get('started_at'):
                continue
            t = parse_ts(row['started_at'])
            if not (start <= t <= end):
                continue
            outcomes[row.get('communication_outcome')] += 1
            times.append(t)
    times.sort()
    for a, b in zip(times, times[1:]):
        dt = (b - a).total_seconds()
        if dt > 3.0:
            gaps.append({'after_utc': iso(a), 'before_utc': iso(b), 'gap_s': rnd(dt, 3)})
    failed_blocks = []
    blocks_path = base / 'blocks.jsonl.gz'
    if blocks_path.exists():
        with gzip.open(blocks_path, 'rt', encoding='utf-8') as fh:
            for line in fh:
                row = json.loads(line)
                if row.get('outcome') == 'success' or not row.get('request_started_at'):
                    continue
                t = parse_ts(row['request_started_at'])
                if start <= t <= end:
                    failed_blocks.append({'time_utc': iso(t), 'block': row.get('name'),
                                          'outcome': row.get('outcome'), 'error': row.get('error')})
    system_events = []
    sl_path = base / 'system_log_events.jsonl.gz'
    if sl_path.exists():
        with gzip.open(sl_path, 'rt', encoding='utf-8') as fh:
            for line in fh:
                row = json.loads(line)
                t = parse_ts(row['timestamp_utc'])
                if start <= t <= end:
                    system_events.append({k: row.get(k) for k in (
                        'timestamp_utc', 'device_id', 'event_type', 'severity', 'message',
                        'verification_status')})
    return {
        'cycle_outcomes': dict(outcomes),
        'max_gap_s': rnd(max((b - a).total_seconds() for a, b in zip(times, times[1:])), 3) if len(times) > 1 else 0.0,
        'gaps_over_3s': gaps,
        'failed_blocks': failed_blocks,
        'system_log_events': system_events,
    }


def observation_timeline(telemetry: Telemetry, commands: list[dict], start: datetime, end: datetime,
                         initial_mode=3, initial_schedule=(0, 100, 400)) -> list[dict]:
    """State-interval reconstruction over command boundaries in the observation window."""
    mode = initial_mode
    schedule = initial_schedule
    bounds = [start]
    for cmd in commands:
        bounds.append(parse_ts(cmd['time_utc']))
    bounds.append(end)
    rows = []
    for i in range(len(bounds) - 1):
        a, z = bounds[i], bounds[i + 1]
        cmd = commands[i - 1] if i > 0 else None
        if cmd:
            proposed = cmd.get('proposed_value')
            if isinstance(proposed, dict):
                if 'energy_storage_mode' in proposed:
                    mode = proposed['energy_storage_mode']
                elif 'gdes_w' in proposed:
                    schedule = (proposed['gdes_w'], proposed['blo_w'], proposed['bup_w'])
                elif 'blo_w' in proposed and 'gdes_w' not in proposed:
                    pass
        duration = (z - a).total_seconds()
        if duration <= 0:
            continue
        metrics = window_metrics(telemetry, a, z)
        m = metrics['metrics']

        def mean(name):
            return rnd(m[name]['mean']) if name in m else None
        if not m or not m.get('battery1_power'):
            n = metrics.get('n_cycles', 0)
            bat = inv = pcc = loadsys = pv1 = dcbus = ipcc = None
        else:
            n = metrics['n_cycles']
            bat = mean('battery1_power')
            inv = mean('inverter_active_power_total')
            pcc = mean('pcc_active_power_total')
            loadsys = mean('active_power_load_system_reported')
            pv1 = mean('pv1_power')
            dcbus = mean('dc_bus_voltage')
            ipcc = mean('pcc_current_l1')
        rows.append({
            'start_utc': iso(a), 'end_utc': iso(z), 'duration_s': rnd(duration, 3),
            'n_cycles': n, 'command_type': cmd['command_type'] if cmd else None,
            'proposed_value': cmd.get('proposed_value') if cmd else None,
            'readback_value': cmd.get('readback_value') if cmd else None,
            'readback_match': cmd.get('readback_match') if cmd else None,
            'mode_after': mode,
            'schedule_after_w': {'gdes_w': schedule[0], 'blo_w': schedule[1], 'bup_w': schedule[2]},
            'battery_power_w': bat, 'inverter_active_power_w': inv,
            'pcc_active_power_raw_w': pcc,
            'system_load_0x04af_w': loadsys, 'pv1_power_w': pv1,
            'dc_bus_voltage_v': dcbus, 'pcc_current_l1_a': ipcc,
        })
    return rows


def classify_outcome(battery_power_w) -> str:
    if battery_power_w is None:
        return 'no_telemetry'
    if battery_power_w >= 80.0:
        return 'tracking_high'
    if battery_power_w <= 40.0:
        return 'low_branch'
    return 'intermediate'


def analyze_identical_schedule_history(evidence_root: Path, audit: dict,
                                       observation_metrics: dict) -> dict:
    """All preserved zero-PV Passive -100/100/400 intervals plus the observation."""
    commands = []
    db_path = evidence_root / 'observation-20261223T2031Z-ari-favourable-charging' / 'audit' / 'control-audit.sqlite'
    if db_path.exists():
        con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        con.row_factory = sqlite3.Row
        for row in con.execute(
                'SELECT recorded_at, command_type, payload_json FROM physical_commands '
                'WHERE device_id=? ORDER BY recorded_at', ('inverter_home',)):
            t = parse_ts(row['recorded_at'])
            if parse_ts('2026-12-22T14:34:00+00:00') <= t <= parse_ts('2026-12-22T18:23:32+00:00'):
                payload = json.loads(row['payload_json'] or '{}')
                commands.append({
                    'time': t, 'type': row['command_type'],
                    'proposed': payload.get('proposed_value'),
                })
        con.close()
    bundle_names = [
        'latest-manual-experiments-20261222T20261222T175123Z',
        'latest-manual-experiments-20261222T20261222T182332Z-post-edad858',
    ]
    merged_series = {}
    for name in bundle_names:
        tel = load_telemetry(evidence_root / name, 'inverter_home')
        if tel is None:
            continue
        for series_name, rows in tel.series.items():
            target = merged_series.setdefault(series_name, {})
            for t, v, _ in rows:
                target[t] = v
    merged = Telemetry({k: sorted((t, v, None) for t, v in m.items())
                        for k, m in merged_series.items()}, [])
    mode = None
    schedule = (0, 0, 0)
    intervals = []
    for i, cmd in enumerate(commands):
        prop = cmd['proposed']
        if isinstance(prop, dict):
            if 'energy_storage_mode' in prop:
                mode = prop['energy_storage_mode']
            elif 'gdes_w' in prop:
                schedule = (prop['gdes_w'], prop['blo_w'], prop['bup_w'])
        cmd['mode_after'] = mode
        cmd['schedule_after'] = schedule
    for i, cmd in enumerate(commands):
        if cmd['mode_after'] != 3 or cmd['schedule_after'] != (-100, 100, 400):
            continue
        a = cmd['time']
        z = commands[i + 1]['time'] if i + 1 < len(commands) else parse_ts('2026-12-22T18:23:32+00:00')
        duration = (z - a).total_seconds()
        if duration < 3.0:
            continue
        guard_start = a + __import__('datetime').timedelta(seconds=5)
        wm = window_metrics(merged, guard_start, z)
        m = wm.get('metrics', {})
        bat = m.get('battery1_power', {}).get('mean')
        # Find the most recent high-Blo trigger (>=240 W) since the current
        # continuous mode-3 entry. A later mode change / restore resets the
        # comparison boundary.
        trigger = None
        for prev in reversed(commands[:i]):
            if prev['mode_after'] != 3:
                break
            prop = prev['proposed']
            if isinstance(prop, dict) and prop.get('blo_w', 0) >= 240:
                trigger = {'time_utc': iso(prev['time']), 'blo_w': prop.get('blo_w'),
                           'gdes_w': prop.get('gdes_w'), 'bup_w': prop.get('bup_w'),
                           'seconds_before_interval': rnd((a - prev['time']).total_seconds(), 3)}
                break
        prior_schedule = None
        for prev in reversed(commands[:i]):
            prop = prev['proposed']
            if isinstance(prop, dict) and 'gdes_w' in prop:
                prior_schedule = {'gdes_w': prop.get('gdes_w'), 'blo_w': prop.get('blo_w'),
                                  'bup_w': prop.get('bup_w')}
                break
        last_mode_change = None
        for prev in reversed(commands[:i + 1]):
            prop = prev['proposed']
            if isinstance(prop, dict) and 'energy_storage_mode' in prop:
                last_mode_change = {'time_utc': iso(prev['time']),
                                    'from_mode': None, 'to_mode': prop.get('energy_storage_mode')}
                break
        intervals.append({
            'source': '2026-12-22 preserved latest-manual bundles',
            'window_start_utc': iso(a), 'window_end_utc': iso(z),
            'duration_s': rnd(duration, 3),
            'settled_from_utc': iso(guard_start),
            'n_cycles': wm.get('n_cycles'),
            'mode': 3, 'schedule': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
            'previous_schedule': prior_schedule,
            'last_mode_change': last_mode_change,
            'preceding_high_blo_trigger_since_mode3_entry': trigger,
            'battery_power_w': rnd(bat), 'inverter_active_power_w': m.get('inverter_active_power_total', {}).get('mean'),
            'pcc_active_power_raw_w': m.get('pcc_active_power_total', {}).get('mean'),
            'system_load_0x04af_w': m.get('active_power_load_system_reported', {}).get('mean'),
            'pv1_power_w': m.get('pv1_power', {}).get('mean'),
            'dc_bus_voltage_v': m.get('dc_bus_voltage', {}).get('mean'),
            'residual_p_w': wm.get('derived', {}).get('residual_p_bat_plus_inv_minus_pv_w'),
            'outcome': classify_outcome(bat),
        })
    # Add the 2026-12-23 observation interval itself.
    obs_cmd_time = parse_ts('2026-12-23T20:27:44.109064+00:00')
    obs_end = parse_ts('2026-12-23T20:38:16.702620+00:00')
    wm = observation_metrics
    m = wm.get('metrics', {})
    obs_bat = m.get('battery1_power', {}).get('mean')
    intervals.append({
        'source': '2026-12-23 observation bundle',
        'window_start_utc': iso(obs_cmd_time), 'window_end_utc': iso(obs_end),
        'duration_s': rnd((obs_end - obs_cmd_time).total_seconds(), 3),
        'settled_from_utc': '2026-12-23T20:28:00+00:00',
        'n_cycles': wm.get('n_cycles'), 'mode': 3,
        'schedule': {'gdes_w': -100, 'blo_w': 100, 'bup_w': 400},
        'previous_schedule': {'gdes_w': -100, 'blo_w': 160, 'bup_w': 400},
        'last_mode_change': {'time_utc': '2026-12-23T20:03:03.834809+00:00', 'to_mode': 3},
        'preceding_high_blo_trigger_since_mode3_entry': {
            'time_utc': '2026-12-23T20:27:13.581107+00:00', 'blo_w': 250,
            'gdes_w': -100, 'bup_w': 400,
            'seconds_before_interval': rnd((obs_cmd_time - parse_ts('2026-12-23T20:27:13.581107+00:00')).total_seconds(), 3)},
        'battery_power_w': rnd(obs_bat),
        'inverter_active_power_w': m.get('inverter_active_power_total', {}).get('mean'),
        'pcc_active_power_raw_w': m.get('pcc_active_power_total', {}).get('mean'),
        'system_load_0x04af_w': m.get('active_power_load_system_reported', {}).get('mean'),
        'pv1_power_w': m.get('pv1_power', {}).get('mean'),
        'dc_bus_voltage_v': m.get('dc_bus_voltage', {}).get('mean'),
        'residual_p_w': wm.get('derived', {}).get('residual_p_bat_plus_inv_minus_pv_w'),
        'outcome': classify_outcome(obs_bat),
    })
    dec22 = [x for x in intervals if x['source'].startswith('2026-12-22')]
    counts = Counter(x['outcome'] for x in intervals)
    trigger_assoc = {
        'tracking_with_high_blo_since_mode3_entry': sum(
            1 for x in intervals if x['outcome'] == 'tracking_high'
            and x['preceding_high_blo_trigger_since_mode3_entry']),
        'tracking_total': sum(1 for x in intervals if x['outcome'] == 'tracking_high'),
        'low_with_high_blo_since_mode3_entry': sum(
            1 for x in intervals if x['outcome'] == 'low_branch'
            and x['preceding_high_blo_trigger_since_mode3_entry']),
        'low_total': sum(1 for x in intervals if x['outcome'] == 'low_branch'),
    }
    return {
        'dec22_historical_intervals': dec22,
        'observation_interval': intervals[-1],
        'all_intervals': intervals,
        'summary': {
            'dec22_total': len(dec22),
            'dec22_tracking_100w': sum(1 for x in dec22 if x['outcome'] == 'tracking_high'),
            'dec22_low_branch': sum(1 for x in dec22 if x['outcome'] == 'low_branch'),
            'dec22_other': sum(1 for x in dec22 if x['outcome'] not in ('tracking_high', 'low_branch')),
            'all_total': len(intervals),
            'outcome_counts': dict(counts),
            'trigger_association': trigger_assoc,
        },
    }


def analyze_emonio(bundle: Path, telemetry: Telemetry, observation_window: dict) -> dict:
    rec_dir = bundle / 'emonio-recording-20261223T203306Z'
    csv_path = rec_dir / 'measurements.csv'
    session_path = rec_dir / 'session.json'
    if not csv_path.exists():
        return {'available': False}
    rows = []
    with csv_path.open('rt', encoding='utf-8') as fh:
        for row in csv.DictReader(fh):
            if row.get('record_utc'):
                row['_t'] = parse_ts(row['record_utc'])
                rows.append(row)
    session = json.loads(session_path.read_text()) if session_path.exists() else {}
    numeric_keys = [
        'A_vrms', 'A_irms', 'A_p', 'A_q', 'A_s', 'A_pf',
        'B_vrms', 'B_irms', 'B_p', 'B_q', 'B_s', 'B_pf',
        'C_vrms', 'C_irms', 'C_p', 'C_q', 'C_s', 'C_pf',
        'T_p', 'T_q', 'T_s', 'T_pf', 'T_freq',
    ]
    valid = [r for r in rows if r.get('quality') == 'VALID']
    stats = {}
    for key in numeric_keys:
        vals = []
        for r in valid:
            try:
                vals.append(float(r[key]))
            except (KeyError, TypeError, ValueError):
                pass
        if vals:
            stats[key] = stat_block(vals)
    o_start = parse_ts('2026-12-23T20:33:08.112918+00:00')
    o_end = parse_ts(observation_window['window']['last_sample_utc'])
    if rows:
        o_start = max(o_start, rows[0]['_t'])
        o_end = min(o_end, rows[-1]['_t'])
    overlap_rows = [r for r in valid if o_start <= r['_t'] <= o_end]
    overlap_stats = {}
    for key in numeric_keys:
        vals = []
        for r in overlap_rows:
            try:
                vals.append(float(r[key]))
            except (KeyError, TypeError, ValueError):
                pass
        if vals:
            overlap_stats[key] = stat_block(vals)
    # Compare overlap means against SOFAR-reported PCC over the same interval.
    sof = window_metrics(telemetry, o_start, o_end)
    m = sof.get('metrics', {})
    comparison = {'overlap_window_utc': {'start': iso(o_start), 'end': iso(o_end)},
                  'emonio_n_records': len(overlap_rows), 'sofar_n_cycles': sof.get('n_cycles')}
    if overlap_rows and m:
        try:
            em_t_p = float(statistics.mean(float(x['T_p']) for x in overlap_rows))
            em_t_q = float(statistics.mean(float(x['T_q']) for x in overlap_rows))
            em_t_s = float(statistics.mean(float(x['T_s']) for x in overlap_rows))
        except (KeyError, TypeError, ValueError, statistics.StatisticsError):
            em_t_p = em_t_q = em_t_s = None
        sof_pcc = m.get('pcc_active_power_total', {}).get('mean')
        sof_import = -sof_pcc if sof_pcc is not None else None
        diff = em_t_p - sof_import if em_t_p is not None and sof_import is not None else None
        angle = math.degrees(math.atan2(diff, abs(em_t_q))) if diff is not None and em_t_q else None
        comparison['total'] = {
            'emonio_active_w': rnd(em_t_p), 'emonio_reactive_var': rnd(em_t_q),
            'emonio_apparent_va': rnd(em_t_s),
            'sofar_pcc_raw_w': rnd(sof_pcc),
            'sofar_pcc_import_w_preserved_convention': rnd(sof_import),
            'active_difference_emonio_minus_sofar_import_w': rnd(diff),
            'equivalent_phase_angle_deg_at_emonio_q': rnd(angle, 4),
        }
        per_phase = {}
        est = sof.get('phase_estimates', {})
        em_s_sum = 0.0
        for ph, ek in (('1', 'A'), ('2', 'B'), ('3', 'C')):
            try:
                ep = float(statistics.mean(float(x[ek + '_p']) for x in overlap_rows))
                eq = float(statistics.mean(float(x[ek + '_q']) for x in overlap_rows))
                es = float(statistics.mean(float(x[ek + '_s']) for x in overlap_rows))
                ei = float(statistics.mean(float(x[ek + '_irms']) for x in overlap_rows))
                ev = float(statistics.mean(float(x[ek + '_vrms']) for x in overlap_rows))
            except (KeyError, TypeError, ValueError, statistics.StatisticsError):
                continue
            em_s_sum += es
            sp = m.get('pcc_active_power_l' + ph, {}).get('mean')
            s_import = -sp if sp is not None else None
            s_i = m.get('pcc_current_l' + ph, {}).get('mean')
            s_v = m.get('ac_voltage_l' + ph, {}).get('mean')
            diff_ph = ep - s_import if ep is not None and s_import is not None else None
            ang_ph = math.degrees(math.atan2(diff_ph, abs(eq))) if diff_ph is not None and eq else None
            per_phase[f'l{ph}'] = {
                'emonio_p_w': rnd(ep), 'emonio_q_var': rnd(eq), 'emonio_s_va': rnd(es),
                'emonio_i_a': rnd(ei), 'emonio_v_v': rnd(ev),
                'sofar_pcc_raw_p_w': rnd(sp), 'sofar_import_p_w': rnd(s_import),
                'difference_emonio_minus_sofar_import_w': rnd(diff_ph),
                'equivalent_phase_angle_deg': rnd(ang_ph, 4),
                'emonio_over_sofar_current_ratio': rnd(ei / s_i) if s_i else None,
                'emonio_over_sofar_voltage_ratio': rnd(ev / s_v) if s_v else None,
            }
        comparison['per_phase'] = per_phase
        sof_s = est.get('estimated_apparent_total_va')
        comparison['scale'] = {
            'sofar_estimated_apparent_va': sof_s,
            'emonio_phase_sum_apparent_va': rnd(em_s_sum),
            'emonio_over_sofar_apparent_ratio': rnd(em_s_sum / sof_s) if sof_s else None,
            'sofar_estimated_reactive_magnitude_var': est.get('estimated_reactive_magnitude_var'),
        }
        # Delta capacitor scale check (both installations have 3 x 50 uF on LOAD).
        try:
            v_ph_means = [float(statistics.mean(float(x[k]) for x in overlap_rows))
                          for k in ('A_vrms', 'B_vrms', 'C_vrms')]
            v_ll = math.sqrt(3) * statistics.mean(v_ph_means)
            ideal_q = -3 * 2 * math.pi * 50 * 50e-6 * v_ll * v_ll
            effective_c = abs(em_t_q) / (3 * 2 * math.pi * 50 * v_ll * v_ll) if v_ll else None
            comparison['delta_capacitor_scale_check'] = {
                'assumed_capacitance_per_delta_branch_uf': 50,
                'emonio_mean_phase_voltage_v': rnd(statistics.mean(v_ph_means)),
                'approx_line_line_voltage_v': rnd(v_ll),
                'ideal_3x50uf_delta_q_var': rnd(ideal_q),
                'observed_emonio_q_var': rnd(em_t_q),
                'implied_effective_capacitance_uf': rnd(effective_c * 1e6, 2) if effective_c else None,
            }
        except (KeyError, TypeError, ValueError, statistics.StatisticsError):
            pass
    # Operator-supplied 20:31 snapshot comparison.
    op_p = OPERATOR_EMONIO_2031Z['total_active_w']
    op_q = OPERATOR_EMONIO_2031Z['total_reactive_var']
    op_pcc_import = OPERATOR_EMONIO_2031Z['sofar_pcc_import_w_under_preserved_convention']
    op_diff = op_pcc_import - op_p
    prompt_check = {
        'operator_snapshot': OPERATOR_EMONIO_2031Z,
        'active_difference_sofar_import_minus_emonio_w': rnd(op_diff),
        'equivalent_phase_angle_deg_at_operator_q': rnd(math.degrees(math.atan2(op_diff, abs(op_q))), 4),
        'operator_pf_from_p_over_s': rnd(abs(op_p) / OPERATOR_EMONIO_2031Z['total_apparent_va'], 6),
        'operator_angle_from_pf_deg': rnd(90.0 - math.degrees(math.asin(
            min(1.0, abs(op_p) / OPERATOR_EMONIO_2031Z['total_apparent_va']))), 4),
        'raw_emonio_record_at_2031z_present': False,
        'note': ('The preserved Emonio recording started 2026-12-23T20:33:06.810Z, '
                 'about two minutes after the operator snapshot; the 20:31 values are '
                 'operator-supplied external evidence, while the recording independently '
                 'confirms the same high-Q near-zero-PF regime from 20:33 UTC.'),
    }
    return {
        'available': True,
        'recording_snapshot': {
            'session_id': session.get('session_id'), 'started_utc': session.get('started_utc'),
            'application_version': session.get('application_version'),
            'recording_interval_s': session.get('recording', {}).get('interval_s'),
            'acquisition_interval_s': session.get('acquisition', {}).get('interval_s'),
            'register_map': session.get('transport', {}).get('register_map'),
            'write_capability': session.get('transport', {}).get('write_capability'),
            'n_rows': len(rows), 'n_valid': len(valid),
            'first_record_utc': iso(rows[0]['_t']) if rows else None,
            'last_record_utc': iso(rows[-1]['_t']) if rows else None,
            'qualities': dict(Counter(r.get('quality') for r in rows)),
            'covers_2031z_observation': (parse_ts(session.get('started_utc')) <= parse_ts('2026-12-23T20:31:00+00:00'))
            if session.get('started_utc') else False,
            'stats_all_valid': stats,
        },
        'overlap_comparison': comparison,
        'operator_snapshot_check': prompt_check,
    }


def analyze_context(evidence_root: Path, start, end) -> dict:
    bundle = evidence_root / 'observation-20261223T2031Z-ari-context-1500Z-1945Z'
    tel = load_telemetry(bundle, 'inverter_home')
    if tel is None:
        return {'available': False}
    pv = tel.maps.get('pv1_power', {})
    pvv = tel.maps.get('pv1_voltage', {})
    transitions_power = []
    prev = None
    for t in sorted(pv):
        key = pv[t] > 0
        if key != prev:
            transitions_power.append({'time_utc': iso(t), 'pv1_power_w': pv[t], 'state': 'nonzero' if key else 'zero'})
            prev = key
    transitions_voltage = []
    prev = None
    for t in sorted(pvv):
        key = pvv[t] > 1.0
        if key != prev:
            transitions_voltage.append({'time_utc': iso(t), 'pv1_voltage_v': pvv[t], 'state': 'above_1v' if key else 'zero'})
            prev = key
    windows = []
    for label, s, e, note in CONTEXT_WINDOWS:
        wm = window_metrics(tel, s, e)
        windows.append({'label': label, 'start_utc': s, 'end_utc': e, 'note': note,
                        'n_cycles': wm.get('n_cycles'), 'metrics': {
                            k: wm.get('metrics', {}).get(k, {}).get('mean')
                            for k in ('battery1_power', 'inverter_active_power_total',
                                      'pcc_active_power_total', 'active_power_load_system_reported',
                                      'load_active_power_total', 'pv1_power', 'dc_bus_voltage',
                                      'pcc_current_l1')},
                        'derived': wm.get('derived'), 'phase_estimates': wm.get('phase_estimates')})
    # DC/PV reported energy over the nonzero-PV1 interval.
    if transitions_power:
        t_on = parse_ts(transitions_power[0]['time_utc'])
        t_off = parse_ts(transitions_power[1]['time_utc']) if len(transitions_power) > 1 else None
        if t_off:
            wm = window_metrics(tel, t_on, t_off)
            pv_energy = {
                'window_utc': {'start': iso(t_on), 'end': iso(t_off)},
                'n_cycles': wm.get('n_cycles'),
                'pv1_power_mean_w': wm.get('metrics', {}).get('pv1_power', {}).get('mean'),
                'pv1_energy_wh_rectangular': wm.get('energy_wh', {}).get('pv1_power', {}).get('energy_wh_rectangular_over_span'),
                'battery_power_mean_w': wm.get('metrics', {}).get('battery1_power', {}).get('mean'),
                'inverter_active_power_mean_w': wm.get('metrics', {}).get('inverter_active_power_total', {}).get('mean'),
                'pcc_active_power_raw_mean_w': wm.get('metrics', {}).get('pcc_active_power_total', {}).get('mean'),
            }
        else:
            pv_energy = {}
    else:
        pv_energy = {}
    return {
        'available': True, 'bundle_name': bundle.name,
        'pv1_power_transitions': transitions_power,
        'pv1_voltage_transitions': transitions_voltage,
        'pv1_nonzero_window': pv_energy,
        'selected_zero_pv_windows': windows,
    }


def historical_windows(evidence_root: Path) -> list[dict]:
    cache = {}

    def get_tel(kind: str, bundle_name: str, device: str):
        key = (kind, bundle_name, device)
        if key in cache:
            return cache[key]
        bundle = evidence_root / bundle_name
        if kind == 'decoded_csv':
            path = bundle / ('ari_decoded.csv.gz' if device == 'inverter_home' else 'labor_decoded.csv.gz')
            if not path.exists():
                path = bundle / ('ari_decoded.csv' if device == 'inverter_home' else 'labor_decoded.csv')
            tel = load_decoded_csv(path, device)
        else:
            tel = load_telemetry(bundle, device)
        cache[key] = tel
        return tel

    out = []
    for label, spec in SELECTED_COMPARISON_WINDOWS.items():
        tel = get_tel(spec['kind'], spec['bundle'], spec['device'])
        if tel is None:
            out.append({'label': label, 'available': False, 'source_bundle': spec['bundle']})
            continue
        wm = window_metrics(tel, spec['start'], spec['end'])
        out.append({
            'label': label, 'available': True, 'source_bundle': spec['bundle'],
            'device': spec['device'], 'mode': spec['mode'], 'schedule': spec['schedule'],
            'context': spec['context'], 'window': wm.get('window'), 'n_cycles': wm.get('n_cycles'),
            'metrics': {k: wm.get('metrics', {}).get(k, {}).get('mean') for k in (
                'battery1_power', 'inverter_active_power_total', 'pcc_active_power_total',
                'active_power_load_system_reported', 'load_active_power_total',
                'pv1_power', 'dc_bus_voltage', 'battery1_current', 'battery1_voltage',
                'pcc_current_l1', 'pcc_current_l2', 'pcc_current_l3')},
            'derived': wm.get('derived'), 'phase_estimates': wm.get('phase_estimates'),
        })
    return out


def energy_summary(observation_metrics: dict, emonio: dict, context: dict) -> dict:
    m = observation_metrics.get('metrics', {})
    e = observation_metrics.get('energy_wh', {})
    overlap = emonio.get('overlap_comparison', {}) if emonio.get('available') else {}
    ov = overlap.get('overlap_window_utc') if overlap else None
    ov_energy = {}
    if ov:
        span_s = (parse_ts(ov['end']) - parse_ts(ov['start'])).total_seconds()
        sof_import = overlap.get('total', {}).get('sofar_pcc_import_w_preserved_convention')
        em_p = overlap.get('total', {}).get('emonio_active_w')
        ov_energy = {
            'overlap_span_s': rnd(span_s, 3),
            'emonio_import_wh': rnd(em_p * span_s / 3600.0) if em_p is not None else None,
            'sofar_pcc_import_wh': rnd(sof_import * span_s / 3600.0) if sof_import is not None else None,
        }
    return {
        'observation_reported_energy_wh_over_span': e,
        'observation_derived': observation_metrics.get('derived'),
        'emonio_overlap_energy': ov_energy,
        'reported_pv1_nonzero_window': context.get('pv1_nonzero_window') if context.get('available') else None,
        'interpretation': {
            'battery_reported_energy_wh': e.get('battery1_power', {}).get('energy_wh_rectangular_over_span'),
            'battery_vi_energy_wh_approx': rnd(
                observation_metrics.get('derived', {}).get('battery_vi_w')
                * observation_metrics.get('window', {}).get('span_s', 0) / 3600.0)
            if observation_metrics.get('derived', {}).get('battery_vi_w') is not None else None,
            'pcc_import_reported_energy_wh': e.get('pcc_active_power_total', {}).get('energy_wh_rectangular_over_span') is not None
            and rnd(-e['pcc_active_power_total']['energy_wh_rectangular_over_span']) or None,
            'inverter_draw_reported_energy_wh': rnd(-e['inverter_active_power_total']['energy_wh_rectangular_over_span'])
            if e.get('inverter_active_power_total') else None,
            'system_load_reported_energy_wh': e.get('active_power_load_system_reported', {}).get('energy_wh_rectangular_over_span'),
            'reported_pv_energy_wh': e.get('pv1_power', {}).get('energy_wh_rectangular_over_span'),
            'no_net_energy_gain_claimed': True,
            'notes': [
                'SOFAR reported PCC import approximately equals inverter AC draw plus 0x04AF system load over the settled window.',
                'Emonio overlap active energy is far below SOFAR inverter AC draw alone; this cannot establish reduced real grid energy without synchronized calibrated metering.',
                'Reactive delta-capacitor current cannot supply net real energy; the ~1 degree equivalent phase shift at ~8.5 kvar is the leading quantitative explanation of the active-power discrepancy.',
                'Reported PV1/PV2 are zero during the observation; the external DC supply physical state requires operator confirmation and is not inferred from zero reported PV.',
            ],
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    repo_root = Path(__file__).resolve().parents[2]
    ap.add_argument('--evidence-root', default=str(repo_root / '.private-evidence'))
    ap.add_argument('--observation-bundle', default=None)
    ap.add_argument('--output-dir', default=None)
    ap.add_argument('--skip-history', action='store_true',
                    help='skip loading earlier preserved reference bundles')
    args = ap.parse_args()

    evidence_root = Path(args.evidence_root)
    bundle = Path(args.observation_bundle) if args.observation_bundle else (
        evidence_root / 'observation-20261223T2031Z-ari-favourable-charging')
    out_dir = Path(args.output_dir) if args.output_dir else (
        evidence_root / 'research-analysis-output' / 'favourable-charging-20261223')
    out_dir.mkdir(parents=True, exist_ok=True)

    tel = load_telemetry(bundle, 'inverter_home')
    if tel is None:
        raise SystemExit(f'Observation telemetry not found under {bundle}')
    start = parse_ts('2026-12-23T20:28:00+00:00')
    last_cycle = max(tel.maps.get('battery1_power', {}))
    obs_window = window_metrics(tel, start, last_cycle)
    bundle_manifest = verify_bundle_manifest(bundle)
    context_bundle = evidence_root / 'observation-20261223T2031Z-ari-context-1500Z-1945Z'
    context_manifest = verify_bundle_manifest(context_bundle)
    audit = load_audit_commands(bundle, parse_ts('2026-12-23T19:45:00+00:00'),
                               parse_ts('2026-12-23T20:40:00+00:00'))
    commands = audit.get('commands', [])
    timeline = observation_timeline(tel, commands, parse_ts('2026-12-23T19:45:00+00:00'),
                                    last_cycle, initial_mode=3, initial_schedule=(0, 0, 0))
    aux = load_aux_evidence(bundle, last_cycle)
    comm = communication_quality(bundle, parse_ts('2026-12-23T20:28:00+00:00'), last_cycle)
    emonio = analyze_emonio(bundle, tel, obs_window)
    identical = analyze_identical_schedule_history(evidence_root, audit, obs_window)
    context = analyze_context(evidence_root, parse_ts('2026-12-23T15:00:00+00:00'),
                              parse_ts('2026-12-23T19:45:00+00:00'))
    comparisons = [] if args.skip_history else historical_windows(evidence_root)

    summary = {
        'contract': CONTRACT,
        'read_only': True,
        'physical_control': False,
        'generated_at': iso(datetime.now(timezone.utc)),
        'evidence': {
            'observation_bundle': bundle.name,
            'observation_manifest': bundle_manifest,
            'context_bundle': context_bundle.name if context_bundle.exists() else None,
            'context_manifest': context_manifest,
            'emonio_recording_snapshot_dir': 'emonio-recording-20261223T203306Z',
            'notes': [
                'Raw private evidence stays under .private-evidence and is excluded from Git.',
                'No device, gateway, service, database write or network call was made.',
                'The 20:31 UTC Emonio values are operator-supplied external evidence; the raw Emonio recording snapshot starts at 20:33:06.810 UTC.',
            ],
        },
        'operator_snapshot_2031z': OPERATOR_EMONIO_2031Z,
        'observation': {
            'settled_window_utc': {'start': '2026-12-23T20:28:00+00:00', 'end': iso(last_cycle)},
            'metrics': obs_window,
            'auxiliary': aux,
            'communication_quality': comm,
            'audit': audit,
        },
        'observation_timeline': timeline,
        'emonio': emonio,
        'identical_schedule_history': identical,
        'context': context,
        'comparison_windows': comparisons,
        'energy': energy_summary(obs_window, emonio, context),
    }
    (out_dir / 'summary.json').write_text(json.dumps(summary, indent=2, sort_keys=True) + '\n', encoding='utf-8')

    # Timeline CSV
    timeline_fields = [
        'start_utc', 'end_utc', 'duration_s', 'n_cycles', 'command_type', 'proposed_value',
        'readback_match', 'mode_after', 'battery_power_w', 'inverter_active_power_w',
        'pcc_active_power_raw_w', 'system_load_0x04af_w', 'pv1_power_w',
        'dc_bus_voltage_v', 'pcc_current_l1_a',
    ]
    with (out_dir / 'observation_timeline.csv').open('w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=timeline_fields)
        w.writeheader()
        for row in timeline:
            out = {k: row.get(k) for k in timeline_fields}
            if isinstance(out.get('proposed_value'), (dict, list)):
                out['proposed_value'] = json.dumps(out['proposed_value'], sort_keys=True)
            w.writerow(out)

    # Identical schedule history CSV
    hist_fields = [
        'source', 'window_start_utc', 'window_end_utc', 'duration_s', 'n_cycles',
        'outcome', 'battery_power_w', 'inverter_active_power_w', 'pcc_active_power_raw_w',
        'system_load_0x04af_w', 'pv1_power_w', 'dc_bus_voltage_v', 'residual_p_w',
        'preceding_high_blo_trigger_since_mode3_entry', 'previous_schedule', 'last_mode_change',
    ]
    with (out_dir / 'identical_schedule_history.csv').open('w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=hist_fields)
        w.writeheader()
        for row in identical['all_intervals']:
            out = {k: row.get(k) for k in hist_fields}
            for k in ('preceding_high_blo_trigger_since_mode3_entry', 'previous_schedule', 'last_mode_change'):
                if isinstance(out.get(k), (dict, list)):
                    out[k] = json.dumps(out[k], sort_keys=True)
            w.writerow(out)

    # Comparison windows CSV
    cmp_fields = [
        'label', 'available', 'source_bundle', 'device', 'mode', 'schedule', 'context',
        'window_start_utc', 'window_end_utc', 'n_cycles', 'battery_power_w',
        'battery_vi_w', 'inverter_active_power_w', 'pcc_active_power_raw_w',
        'system_load_0x04af_w', 'load_active_power_total_w', 'pv1_power_w',
        'dc_bus_voltage_v', 'pcc_current_l1_a', 'estimated_apparent_total_va',
        'estimated_pf_total', 'residual_p_w',
    ]
    with (out_dir / 'comparison_windows.csv').open('w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=cmp_fields)
        w.writeheader()
        for row in comparisons:
            m = row.get('metrics', {})
            d = row.get('derived', {})
            pe = row.get('phase_estimates', {})
            win = row.get('window', {}) or {}
            w.writerow({
                'label': row.get('label'), 'available': row.get('available'),
                'source_bundle': row.get('source_bundle'), 'device': row.get('device'),
                'mode': row.get('mode'), 'schedule': row.get('schedule'),
                'context': row.get('context'),
                'window_start_utc': win.get('first_sample_utc'),
                'window_end_utc': win.get('last_sample_utc'),
                'n_cycles': row.get('n_cycles'),
                'battery_power_w': m.get('battery1_power'),
                'battery_vi_w': d.get('battery_vi_w'),
                'inverter_active_power_w': m.get('inverter_active_power_total'),
                'pcc_active_power_raw_w': m.get('pcc_active_power_total'),
                'system_load_0x04af_w': m.get('active_power_load_system_reported'),
                'load_active_power_total_w': m.get('load_active_power_total'),
                'pv1_power_w': m.get('pv1_power'),
                'dc_bus_voltage_v': m.get('dc_bus_voltage'),
                'pcc_current_l1_a': m.get('pcc_current_l1'),
                'estimated_apparent_total_va': pe.get('estimated_apparent_total_va'),
                'estimated_pf_total': pe.get('estimated_pf_total'),
                'residual_p_w': d.get('residual_p_bat_plus_inv_minus_pv_w'),
            })

    print(json.dumps({
        'output_dir': str(out_dir),
        'observation_battery_w': obs_window.get('metrics', {}).get('battery1_power', {}).get('mean'),
        'observation_inverter_w': obs_window.get('metrics', {}).get('inverter_active_power_total', {}).get('mean'),
        'observation_pcc_w': obs_window.get('metrics', {}).get('pcc_active_power_total', {}).get('mean'),
        'observation_residual_w': obs_window.get('derived', {}).get('residual_p_bat_plus_inv_minus_pv_w'),
        'emonio_overlap': emonio.get('overlap_comparison', {}).get('total') if emonio.get('available') else None,
        'prompt_angle_deg': emonio.get('operator_snapshot_check', {}).get('equivalent_phase_angle_deg_at_operator_q') if emonio.get('available') else None,
        'identical_schedule_summary': identical.get('summary'),
        'pv1_transitions': context.get('pv1_power_transitions') if context.get('available') else None,
    }, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
