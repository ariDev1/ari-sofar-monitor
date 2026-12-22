#!/usr/bin/env bash
# Focused validation for research-only changes. No device, service, database or
# network access. Uses a temporary directory for generated files/bytecode.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "[1/5] Python compile check"
PYTHONPYCACHEPREFIX="$TMP/pycache" python3 -m compileall -q research

echo "[2/5] Offline DS model deterministic checks"
python3 research/models/simulate_ds_passive.py --extended > "$TMP/extended.txt"
cmp "$TMP/extended.txt" research/models/expected/simulate_ds_passive_extended_output.txt
python3 research/models/simulate_ds_passive.py --active-feedback > "$TMP/active.txt"
cmp "$TMP/active.txt" research/models/expected/active_feedback_output.txt
python3 research/models/simulate_ds_passive.py --passive-minimum > "$TMP/minimum.txt"
cmp "$TMP/minimum.txt" research/models/expected/passive_minimum_output.txt

echo "[3/5] Verified helper/array/allocator invariant tests"
PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_ds_passive_invariants.py

echo "[4/5] Measurement analyzers (only if preserved private evidence exists)"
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
  echo "  [optional private-evidence] 2026-12-22 Labor R/C experiment preservation + analysis"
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
fi

echo "[5/5] Research script path hygiene check"
if grep -RInE '/home/|/Users/|192\.168\.|Downloads' research --exclude='verify_research.sh'; then
  echo "ERROR: workstation-specific path detected in research/" >&2
  exit 1
fi
echo "Research validation passed."
