#!/usr/bin/env bash
# Focused validation for research-only changes. No device, service, database or
# network access. Uses a temporary directory for generated files/bytecode.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "[1/7] Python compile check"
PYTHONPYCACHEPREFIX="$TMP/pycache" python3 -m compileall -q research

echo "[2/7] Offline DS/Self-use model deterministic checks"
python3 research/models/simulate_ds_passive.py --extended > "$TMP/extended.txt"
cmp "$TMP/extended.txt" research/models/expected/simulate_ds_passive_extended_output.txt
python3 research/models/simulate_ds_passive.py --active-feedback > "$TMP/active.txt"
cmp "$TMP/active.txt" research/models/expected/active_feedback_output.txt
python3 research/models/simulate_ds_passive.py --passive-minimum > "$TMP/minimum.txt"
cmp "$TMP/minimum.txt" research/models/expected/passive_minimum_output.txt
python3 research/models/simulate_ds_passive.py --self-use > "$TMP/selfuse.txt"
cmp "$TMP/selfuse.txt" research/models/expected/selfuse_output.txt

echo "[3/7] Verified helper/array/allocator and Self-use invariant tests"
PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_ds_passive_invariants.py
PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_selfuse_invariants.py
PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_control_authority.py

echo "[4/7] Measurement analyzers (only if preserved private evidence exists)"
EVIDENCE_ROOT="${RESEARCH_EVIDENCE_ROOT:-$ROOT/.private-evidence}"
if [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ] && \
   [ -d "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z" ]; then
  python3 research/measurement/compare_pcc_windows.py \
    --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/measurement" >/dev/null
  python3 research/measurement/analyze_pcc_balance.py \
    --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/measurement" >/dev/null
  python3 research/measurement/analyze_timing.py \
    --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/measurement" >/dev/null
  python3 - "$TMP/measurement/pcc_balance_analysis.json" <<'PY'
import json, sys
j = json.load(open(sys.argv[1]))
d = j['_decomposition_B_minus_C']
assert abs(abs(d['pcc_difference_B_minus_C']) - 94.83135960967219) < 0.01, d
assert abs(j['ARI_L12_20261219']['summary']['active_power_load_system_reported']['mean'] - 71.87871581450653) < 0.01
assert j['LABOR_C_20261221']['checks']['system_load_zero_fraction'] == 1.0
print('  measurement reproducibility checks passed')
PY
  if [ -d "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" ]; then
    python3 research/measurement/analyze_pcc_correlations.py \
      --data-dir "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" \
      --output-dir "$TMP/correlations" >/dev/null
    test -s "$TMP/correlations/pcc_correlation_sync_summary.json"
    echo "  correlation analyzer smoke check passed"
  fi
  if [ -d "$EVIDENCE_ROOT/experiment-20261219T085229Z-090729Z" ]; then
    python3 research/measurement/analyze_passive_minimum.py \
      --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/measurement" >/dev/null
    python3 - "$TMP/measurement/passive_minimum_premise.json" <<'PY2'
import json, sys
j = json.load(open(sys.argv[1]))
s1 = j['ARI_S1_20261219_0852']
s2 = j['ARI_S2_20261219_0902']
l12 = j['ARI_L12_20261219_1014']
lab = j['LABOR_C_20261221_2022']
assert abs(s1['battery_power_w']['mean'] - 10.814558058925476) < 1e-6
assert abs(s2['battery_power_w']['mean'] - 10.968523002421307) < 1e-6
assert abs(l12['battery_power_w']['mean'] - 50.023781212841854) < 1e-6
assert abs(lab['battery_power_w']['mean'] - 44.333333333333336) < 1e-6
assert s1['auxiliary_readbacks']['passive_setpoints']['distinct_raw'][0]['raw'] == [0,0,0,50,0,400]
assert s2['auxiliary_readbacks']['passive_setpoints']['distinct_raw'][0]['raw'] == [0,0,0,100,0,400]
assert l12['auxiliary_readbacks']['passive_setpoints']['distinct_raw'][0]['raw'] == [0,0,0,50,0,400]
assert lab['auxiliary_readbacks']['passive_setpoints']['distinct_raw'][0]['raw'] == [0,0,0,50,0,400]
assert s1['window']['gaps_over_5s'] == 0 and l12['window']['gaps_over_5s'] == 0
print('  passive-minimum premise reproducibility checks passed')
PY2
  else
    echo "  skipped passive-minimum reconstruction: E1 evidence directory not present"
  fi
else
  echo "  skipped: preserved private evidence directories not present under $EVIDENCE_ROOT"
fi

if [ -d "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" ]; then
  echo "[5/7] Optional private-evidence: 2026-12-22 Labor R/C/Self-use preservation + analysis"
  (cd "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" && sha256sum -c SHA256SUMS >/dev/null)
  python3 research/measurement/analyze_labor_rc_experiment.py \
    --evidence-dir "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" \
    --output-dir "$TMP/labor_rc" --plots-dir "$TMP/labor_rc/plots" >/dev/null
  python3 - "$TMP/labor_rc/labor_rc_experiment_summary.json" <<'PY2'
import json, sys
j = json.load(open(sys.argv[1]))
ev = j['events']
assert 'capacitor_disconnect' in ev and 'bulbs_connected' in ev
assert 'bulbs_disconnected' in ev and 'capacitor_reconnect' in ev
st = j['phase_stats']
assert abs(st['phase_a']['battery1_power']['mean'] - (-38.297872340425535)) < 0.01
assert abs(st['phase_b']['battery1_power']['mean'] - (-158.4153005464481)) < 0.01
assert abs(st['phase_c']['battery1_power']['mean'] - 77.6706827309237) < 0.01
assert abs(st['baseline_pre5']['load_active_power_total']['mean'] - 193.05369127516778) < 0.01
assert abs(st['phase_b']['load_active_power_total']['mean'] - 90.0) < 0.01
assert abs(st['phase_c']['active_power_load_system_reported']['mean'] - 0.0) < 1e-9
assert abs(st['phase_b']['active_power_load_system_reported']['mean'] - 176.72131147540983) < 0.05
assert abs(st['phase_a']['residual_dc_power']['mean'] - 18.51063829787234) < 0.05
assert abs(st['phase_c']['residual_dc_power']['mean'] - 18.032128514056225) < 0.05
assert abs(j['energy_balance']['phase_c']['residual_p_register']['by_channel_energy_wh'] - 1.2404188916666659) < 0.001
assert j['auxiliary']['mode_summary'] == {'distinct_values': [0], 'n': 36}
assert not j['auxiliary']['fault_summary']['nonzero_words']
print('  Labor R/C experiment reproducibility checks passed')
PY2
  ARI_ARGS=()
  if [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ]; then
    ARI_ARGS+=(--ari-snapshot "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot")
    if [ -d "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" ]; then
      ARI_ARGS+=(--extra-ari-snapshot "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive")
    fi
    if [ -d "$EVIDENCE_ROOT/experiment-20261219T085229Z-090729Z" ]; then
      ARI_ARGS+=(--extra-ari-snapshot "$EVIDENCE_ROOT/experiment-20261219T085229Z-090729Z")
    fi
  fi
  python3 research/measurement/analyze_selfuse_phase_asymmetry.py \
    --evidence-dir "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" \
    --output-dir "$TMP/selfuse" --plots-dir "$TMP/selfuse/plots" "${ARI_ARGS[@]}" >/dev/null
  python3 - "$TMP/selfuse/selfuse_phase_asymmetry_summary.json" <<'PY3'
import json, sys
j = json.load(open(sys.argv[1]))
cap = j['capability_masks']
assert cap['ac_mask_hex'] == '0x0000C318630C613F'
assert cap['load_mask_hex'] == '0x000000001C1C1C9F'
assert cap['phase_active_capability_unsupported'] is True
st = j['condition_stats']
assert [round(st['phase_c'][f'inverter_active_power_l{i}']['mean'], 4) for i in (1,2,3)] == [25.0602, -74.9799, -9.5181]
assert st['phase_c']['inverter_active_power_l2']['negative_count'] == 249
assert st['phase_c']['inverter_active_power_l3']['negative_count'] == 179
assert st['phase_b']['load_active_power_l1']['raw_word_histogram'] == {'3': 183}
assert st['phase_b']['load_active_power_total']['raw_word_histogram'] == {'9': 183}
assert st['phase_c']['load_active_power_l1']['raw_word_histogram'] == {'11': 249}
assert st['phase_c']['load_active_power_l2']['raw_word_histogram'] == {'1': 249}
assert st['phase_c']['load_active_power_l3']['raw_word_histogram'] == {'4': 222, '5': 27}
assert j['load_eps_raw_audit']['total_equals_sum_raw_exception_count'] == 20
tr = j['transition_capacitor_reconnect']
assert tr['mixed_inverter_phase_sign_onset']['time_utc'] == '2026-12-22T11:21:29.330393+00:00'
assert tr['full_l1pos_l2neg_l3neg_onset']['time_utc'] == '2026-12-22T11:21:34.346049+00:00'
assert tr['battery_first_positive']['time_utc'] == '2026-12-22T11:21:28.402419+00:00'
assert tr['load_first_ge_160w']['time_utc'] == '2026-12-22T11:21:29.330393+00:00'
head = j['headroom_comparison']['phase_c']
assert abs(head['headroom_threshold_nonbinding_l_v120_w'] - 240.68273092369478) < 0.01
assert abs(head['headroom_threshold_nonbinding_l_v112_w'] - 359.55823293172693) < 0.01
row400 = [r for r in head['conditional_ceilings'] if r['ceiling_w'] == 400][0]
assert abs(row400['h120_minus_h112_w'] - 39.62516733601072) < 0.01
assert row400['h120_max_abs_binds'] is False and row400['h112_max_abs_binds'] is False
assert j['provenance_and_feasibility']['viewer_feasibility']['can_reproduce_labor_selfuse_phase_c_at_ari_via_supported_commands'] is False
if j['ari_zero_pv_scan']:
    ws = j['ari_zero_pv_scan']['windows']
    su = [w for w in ws if w['mode'] == 0]
    assert len(su) == 2 and len([w for w in ws if w['mode'] == 3]) == 2
    long = [w for w in su if w['n'] > 1000][0]
    assert long['start_utc'] == '2026-12-19T09:25:02.793898+00:00'
    assert long['end_utc'] == '2026-12-19T10:03:45.484042+00:00'
    assert abs(long['metrics']['battery1_power']['mean'] - (-51.666666666666664)) < 0.01
    assert abs(long['metrics']['inverter_active_power_total']['mean'] - 73.92515230635335) < 0.01
    assert abs(long['metrics']['load_active_power_total']['mean'] - 171.05354810622552) < 0.01
    assert abs(long['metrics']['active_power_load_system_reported']['mean'] - 75.41340295909487) < 0.01
    assert abs(long['metrics']['residual_dc_power']['mean'] - 22.258485639686683) < 0.05
    early = [w for w in su if w['n'] < 1000][0]
    assert abs(early['metrics']['battery1_power']['mean'] - (-63.88235294117647)) < 0.01
    cmp_long = j['ari_labor_comparison'][long['id']]
    assert abs(cmp_long['ari_battery_minus_labor_c_w'] - (-129.33734939759037)) < 0.01
    extras = {s['directory']: s for s in j['ari_extra_scans']}
    if 'experiment-20261219T085229Z-090729Z' in extras:
        assert len(extras['experiment-20261219T085229Z-090729Z']['zero_pv_windows']) == 1
        assert extras['experiment-20261219T085229Z-090729Z']['zero_pv_windows'][0]['n_cycles'] == 1122
    if 'experiment-20261219T144857Z-state-dependent-passive' in extras:
        assert len(extras['experiment-20261219T144857Z-state-dependent-passive']['rejected_mode_runs']) == 3
print('  Self-use phase/headroom/ARI comparison reproducibility checks passed')
PY3
  test -s "$TMP/selfuse/plots/05_inverter_phase_active_power.svg"
  test -s "$TMP/selfuse/plots/06_load_eps_phase_reporting.svg"
  test -s "$TMP/selfuse/plots/07_phase_c_reconnect_transition.svg"
  if [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ]; then
    test -s "$TMP/selfuse/plots/08_labor_vs_ari_zero_pv_selfuse.svg"
  fi
fi

if [ -f "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z/control-audit-snapshot.sqlite" ] && \
   [ -d "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" ] && \
   [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ] && \
   [ -d "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" ] && \
   [ -d "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z" ]; then
  echo "[6/7] Optional private-evidence: ARI supported-command control-authority identification"
  python3 research/measurement/analyze_control_authority.py \
    --evidence-root "$EVIDENCE_ROOT" \
    --output-dir "$TMP/control-authority" \
    --plots-dir "$TMP/control-authority/plots" >/dev/null
  python3 - "$TMP/control-authority/control_authority_summary.json" <<'PY4'
import json, math, sys
j = json.load(open(sys.argv[1]))
assert j['classification']['result'] == 'C'
assert j['classification']['bounded_external_control_proposed'] is None
inv = j['evidence_inventory']['control_audit_sqlite']
assert inv['sessions_total'] == 80
assert inv['physical_commands_total'] == 335
assert inv['applied_physical_commands_total'] == 333
assert inv['applied_immediate_readback_match_true'] == 333
assert inv['physical_audit_refusals_total'] == 31
assert inv['state_replay_mismatches']['inverter_home'] == []
assert inv['state_replay_mismatches']['inverter_lab'] == []
assert j['auxiliary_readback_verification']['dec19']['verification']['verified_total'] == 50
assert j['auxiliary_readback_verification']['dec21']['verification']['verified_total'] == 7
assert j['operating_points_counts']['ari_19_command_windows'] == 49
assert j['operating_points_counts']['ari_21_command_windows'] == 6
assert j['operating_points_counts']['ari_19_zero_pv_selfuse_state_runs'] == 4
assert j['operating_points_counts']['snapshot_observation_rows'] == 274
s = j['sensitivity']
triggered = s['blo_zero_pv_triggered']
assert len(triggered['points']) == 6
assert abs(triggered['fits_vs_blo']['battery_power_w']['slope'] - 0.9961199294532629) < 1e-6
assert abs(triggered['fits_vs_blo']['pcc_active_power_total_raw_w']['slope'] - (-0.9887408025320945)) < 1e-6
assert abs(triggered['fits_vs_blo']['pcc_vs_battery']['slope'] - (-0.9927766686440509)) < 1e-6
zg = s['gdes_zero_pv']['fits']
assert len(s['gdes_zero_pv']['points']) == 4
assert abs(zg['battery_power_w']['slope'] - 0.0017341753716956444) < 1e-6
assert zg['battery_power_w']['slope_ci95'][0] < 0.0 < zg['battery_power_w']['slope_ci95'][1]
gp = s['gdes_pv_supported']['fits']
assert gp['battery_power_w']['slope'] == 0.0
bup = s['bup_pv_supported']
assert len(bup['contrasts']) == 3
assert bup['status'] == 'not_identified_nonbinding_tested_range'
assert abs(bup['repeat_drift_battery_w'] - (-17.464659889189974)) < 0.01
q = s['q_pv_supported_full_scale']
assert len(q['windows']) == 3
qmap = q['mapping_vs_reactive_telemetry']
assert qmap['pairs_n'] == 25
assert qmap['sign_reversal_observed'] is True
assert abs(qmap['abs_qvar_max_observed'] - 9000.0) < 0.01
assert abs(q['windows'][0]['battery_power_w'] - (-32.608695652173914)) < 0.01
assert abs(q['windows'][1]['pcc_active_power_total_raw_w'] - (-11.052631578947368)) < 0.01
assert abs(q['windows'][2]['pcc_current_l1_a'] - 6.165217391304348) < 0.01
m = s['matrix']
assert m['uncertainty_aware_robust_rank'] == 1
assert m['point_estimate_rank_gdes_blo'] == 2
assert m['gdes_95ci_includes_zero_all_outputs'] is True
assert abs(m['condition_number_gdes_blo_numeric'] - 454.2180577738951) < 0.01
r = j['reachable_region']
assert r['target_region']['zero_pv_ari_observation_count_inside'] == 0
assert r['target_region']['observed'] is False
assert len(r['triggered_branch']['points']) == 6
assert len(r['low_charge_pretrigger_branch']['points']) == 15
assert len(r['selfuse_zero_pv']) == 4
lab = r['labor_reference']
assert abs(lab['battery_power_w'] - 77.6706827309237) < 1e-6
assert abs(lab['inverter_active_power_total_w'] - (-59.63855421686747)) < 1e-6
assert abs(lab['pcc_active_power_total_raw_w'] - 0.5622489959839357) < 1e-6
assert j['supporting_experiments']['remote_on_off_stopped_state'][0]['battery_power_w'] == 0.0
assert j['independent_measurement_status']['contemporaneous_independent_meter_available'] is False
assert not j['independent_measurement_status']['prior_emonio_raw_csv_present']
print('  control-authority identification reproducibility checks passed')
PY4
  test -s "$TMP/control-authority/plots/01_battery_vs_reported_pcc_reachable_region.svg"
  test -s "$TMP/control-authority/plots/02_control_authority_sensitivity_matrix.svg"
  test -s "$TMP/control-authority/plots/03_q_step_active_power_and_currents.svg"
  cmp "$TMP/control-authority/plots/01_battery_vs_reported_pcc_reachable_region.svg" docs/research/assets/ari-control-authority-20261222/01_battery_vs_reported_pcc_reachable_region.svg
  cmp "$TMP/control-authority/plots/02_control_authority_sensitivity_matrix.svg" docs/research/assets/ari-control-authority-20261222/02_control_authority_sensitivity_matrix.svg
  cmp "$TMP/control-authority/plots/03_q_step_active_power_and_currents.svg" docs/research/assets/ari-control-authority-20261222/03_q_step_active_power_and_currents.svg
else
  echo "  skipped control-authority private-evidence checks: required audit/Dec22 bundles not present"
fi

echo "[7/7] Research script path hygiene check"
if grep -RInE '/home/|/Users/|192\.168\.|Downloads' research --exclude='verify_research.sh'; then
  echo "ERROR: workstation-specific path detected in research/" >&2
  exit 1
fi
echo "Research validation passed."
