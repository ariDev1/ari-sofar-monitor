#!/usr/bin/env bash
# Focused offline validation for research-only changes. No device, service,
# database or network access. Generated files/bytecode use a temporary dir.
#
# Default: --changed validates only checks affected by changed/untracked files.
# --all validates every public check and every available private-evidence
# reproduction. --public runs all synthetic/public checks without private data.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

usage() {
  cat <<'USAGE'
Usage: research/verify_research.sh [--changed|--all|--public|--models|--measurement|--firmware] [--base REF]

  --changed       (default) validate only checks affected by changed files
  --base REF      with --changed, include committed changes since merge-base(REF, HEAD)
  --all           run all public and available private-evidence checks
  --public        run all deterministic/synthetic checks, no private evidence
  --models        run offline model reproduction and invariant tests
  --measurement   run measurement analyzer synthetic/private reproductions
  --firmware      run firmware helper tests and migration reproduction
USAGE
}

RUN_MODELS_DS=0
RUN_INVENTORY=0
RUN_TEST_DS=0
RUN_TEST_SELFUSE=0
RUN_TEST_ADAPTIVE=0
RUN_TEST_PEAK=0
RUN_TEST_CONTROL_AUTHORITY=0
RUN_TEST_STATE_AUTHORITY=0
RUN_TEST_LIVE=0
RUN_TEST_PRESET=0
RUN_TEST_HISTORICAL=0
RUN_TEST_MANUAL=0
RUN_TEST_LABOR_MODE4=0
RUN_TEST_SELFUSE_BRANCH=0
RUN_TEST_REGIONS=0
RUN_TEST_SOFAR_FEEDBACK=0
RUN_TEST_CHANNEL_TRANSITION=0
RUN_TEST_FAVOURABLE=0
RUN_FAVOURABLE=0
RUN_TEST_REPRODUCTION=0
RUN_REPRODUCTION=0
RUN_TEST_REPRODUCTION_2148=0
RUN_REPRODUCTION_2148=0
RUN_CHANNEL_EVIDENCE=0
RUN_TEST_INVENTORY=0
RUN_TEST_FIRMWARE=0
RUN_TEST_COMPARE=0
RUN_MEASUREMENT_BASIC=0
RUN_CORRELATIONS=0
RUN_PASSIVE_MIN=0
RUN_LABOR_RC=0
RUN_SELFUSE=0
RUN_CONTROL_AUTHORITY=0
RUN_STATE_AUTHORITY=0
RUN_FIRMWARE_MIGRATION=0
RUN_LIVE=0
RUN_PRESET=0
RUN_HISTORICAL=0
RUN_MANUAL=0
RUN_ADAPTIVE_REPLAY=0
RUN_LABOR_MODE4=0
COMPILE_ALL=0
MODE_CHANGED=0
BASE_REF=""
CHANGED_RESEARCH_PY=()

enable_public() {
  COMPILE_ALL=1
  RUN_MODELS_DS=1
  RUN_INVENTORY=1
  RUN_TEST_DS=1
  RUN_TEST_SELFUSE=1
  RUN_TEST_ADAPTIVE=1
  RUN_TEST_PEAK=1
  RUN_TEST_CONTROL_AUTHORITY=1
  RUN_TEST_STATE_AUTHORITY=1
  RUN_TEST_LIVE=1
  RUN_TEST_PRESET=1
  RUN_TEST_HISTORICAL=1
  RUN_TEST_MANUAL=1
  RUN_TEST_LABOR_MODE4=1
  RUN_TEST_SELFUSE_BRANCH=1
  RUN_TEST_REGIONS=1
  RUN_TEST_SOFAR_FEEDBACK=1
  RUN_TEST_CHANNEL_TRANSITION=1
  RUN_TEST_FAVOURABLE=1
  RUN_TEST_REPRODUCTION=1
  RUN_TEST_REPRODUCTION_2148=1
  RUN_TEST_INVENTORY=1
  RUN_TEST_FIRMWARE=1
  RUN_TEST_COMPARE=1
}

enable_all() {
  enable_public
  RUN_MEASUREMENT_BASIC=1
  RUN_CORRELATIONS=1
  RUN_PASSIVE_MIN=1
  RUN_LABOR_RC=1
  RUN_SELFUSE=1
  RUN_CONTROL_AUTHORITY=1
  RUN_STATE_AUTHORITY=1
  RUN_FIRMWARE_MIGRATION=1
  RUN_LIVE=1
  RUN_PRESET=1
  RUN_HISTORICAL=1
  RUN_MANUAL=1
  RUN_ADAPTIVE_REPLAY=1
  RUN_LABOR_MODE4=1
  RUN_CHANNEL_EVIDENCE=1
  RUN_FAVOURABLE=1
  RUN_REPRODUCTION=1
  RUN_REPRODUCTION_2148=1
}

if [[ $# -eq 0 ]]; then
  set -- --changed
fi
while [[ $# -gt 0 ]]; do
  arg="$1"
  shift
  case "$arg" in
    --changed) MODE_CHANGED=1 ;;
    --base)
      [[ $# -gt 0 ]] || { echo "--base requires a git ref" >&2; usage >&2; exit 2; }
      BASE_REF="$1"; MODE_CHANGED=1; shift
      ;;
    --base=*) BASE_REF="${arg#--base=}"; MODE_CHANGED=1 ;;
    --all) enable_all ;;
    --public|--deterministic) enable_public ;;
    --models)
      COMPILE_ALL=1
      RUN_MODELS_DS=1
      RUN_TEST_DS=1
      RUN_TEST_SELFUSE=1
      RUN_TEST_ADAPTIVE=1
      RUN_TEST_PEAK=1
      ;;
    --measurement)
      COMPILE_ALL=1
      RUN_INVENTORY=1
      RUN_TEST_CONTROL_AUTHORITY=1
      RUN_TEST_STATE_AUTHORITY=1
      RUN_TEST_LIVE=1
      RUN_TEST_PRESET=1
      RUN_TEST_HISTORICAL=1
      RUN_TEST_MANUAL=1
      RUN_TEST_LABOR_MODE4=1
      RUN_TEST_SELFUSE_BRANCH=1
      RUN_TEST_REGIONS=1
      RUN_TEST_SOFAR_FEEDBACK=1
      RUN_TEST_CHANNEL_TRANSITION=1
      RUN_TEST_FAVOURABLE=1
      RUN_TEST_REPRODUCTION=1
      RUN_TEST_REPRODUCTION_2148=1
      RUN_TEST_INVENTORY=1
      RUN_TEST_COMPARE=1
      RUN_FAVOURABLE=1
      RUN_REPRODUCTION=1
      RUN_REPRODUCTION_2148=1
      RUN_MEASUREMENT_BASIC=1
      RUN_CORRELATIONS=1
      RUN_PASSIVE_MIN=1
      RUN_LABOR_RC=1
      RUN_SELFUSE=1
      RUN_CONTROL_AUTHORITY=1
      RUN_STATE_AUTHORITY=1
      RUN_LIVE=1
      RUN_PRESET=1
      RUN_HISTORICAL=1
      RUN_MANUAL=1
      RUN_ADAPTIVE_REPLAY=1
      RUN_LABOR_MODE4=1
      RUN_CHANNEL_EVIDENCE=1
      ;;
    --firmware)
      COMPILE_ALL=1
      RUN_TEST_FIRMWARE=1
      RUN_FIRMWARE_MIGRATION=1
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "$MODE_CHANGED" = 1 ]]; then
  DIFF_REF="HEAD"
  if [[ -n "$BASE_REF" ]]; then
    DIFF_REF="$(git merge-base "$BASE_REF" HEAD 2>/dev/null)" || {
      echo "Cannot resolve merge-base($BASE_REF, HEAD)" >&2
      exit 2
    }
    [[ -n "$DIFF_REF" ]] || { echo "Cannot resolve merge-base($BASE_REF, HEAD)" >&2; exit 2; }
  fi
  while IFS= read -r rel; do
    [[ -z "$rel" ]] && continue
    if [[ "$rel" == *.py && -f "$rel" ]]; then
      CHANGED_RESEARCH_PY+=("$rel")
    fi
    case "$rel" in
      research/verify_research.sh)
        enable_public
        ;;
      research/models/simulate_ds_passive.py|research/models/expected/simulate_ds_passive_*|research/models/test_ds_passive_invariants.py|research/models/test_selfuse_invariants.py)
        RUN_MODELS_DS=1; RUN_TEST_DS=1; RUN_TEST_SELFUSE=1
        ;;
      research/models/adaptive_ems_controller.py)
        RUN_TEST_ADAPTIVE=1; RUN_ADAPTIVE_REPLAY=1
        ;;
      research/models/test_adaptive_ems_controller.py)
        RUN_TEST_ADAPTIVE=1
        ;;
      research/models/simulate_peak_shaving.py|research/models/test_peak_shaving_invariants.py)
        RUN_TEST_PEAK=1
        ;;
      research/measurement/control_restriction_inventory.py|research/measurement/test_control_restriction_inventory.py)
        RUN_INVENTORY=1; RUN_TEST_INVENTORY=1
        ;;
      research/measurement/compare_pcc_windows.py|research/measurement/analyze_pcc_balance.py|research/measurement/analyze_timing.py)
        RUN_MEASUREMENT_BASIC=1
        ;;
      research/measurement/analyze_pcc_correlations.py) RUN_CORRELATIONS=1 ;;
      research/measurement/analyze_passive_minimum.py) RUN_PASSIVE_MIN=1 ;;
      research/measurement/analyze_labor_rc_experiment.py) RUN_LABOR_RC=1 ;;
      research/measurement/analyze_selfuse_phase_asymmetry.py) RUN_SELFUSE=1 ;;
      research/measurement/analyze_control_authority.py)
        RUN_CONTROL_AUTHORITY=1; RUN_TEST_CONTROL_AUTHORITY=1
        ;;
      research/measurement/test_control_authority.py) RUN_TEST_CONTROL_AUTHORITY=1 ;;
      research/measurement/analyze_state_specific_authority.py)
        RUN_STATE_AUTHORITY=1; RUN_TEST_STATE_AUTHORITY=1
        ;;
      research/measurement/test_state_specific_authority.py) RUN_TEST_STATE_AUTHORITY=1 ;;
      research/measurement/analyze_ari_live_operating_point.py)
        RUN_LIVE=1; RUN_TEST_LIVE=1
        ;;
      research/measurement/test_ari_live_operating_point.py) RUN_TEST_LIVE=1 ;;
      research/measurement/analyze_ari_charging_preset.py)
        RUN_PRESET=1; RUN_TEST_PRESET=1
        ;;
      research/measurement/test_ari_charging_preset.py) RUN_TEST_PRESET=1 ;;
      research/measurement/analyze_ari_historical_replay.py)
        RUN_HISTORICAL=1; RUN_TEST_HISTORICAL=1
        ;;
      research/measurement/test_ari_historical_replay.py) RUN_TEST_HISTORICAL=1 ;;
      research/measurement/analyze_ari_manual_dec22.py)
        RUN_MANUAL=1; RUN_TEST_MANUAL=1
        ;;
      research/measurement/test_ari_manual_dec22.py) RUN_TEST_MANUAL=1 ;;
      research/measurement/analyze_labor_mode4_physical.py)
        RUN_LABOR_MODE4=1; RUN_TEST_LABOR_MODE4=1
        ;;
      research/measurement/test_labor_mode4_physical.py) RUN_TEST_LABOR_MODE4=1 ;;
      research/measurement/analyze_selfuse_conditional_branch.py|research/measurement/test_selfuse_conditional_branch.py)
        RUN_TEST_SELFUSE_BRANCH=1 ;;
      research/measurement/analyze_ds_regulation_regions.py|research/measurement/test_ds_regulation_regions.py)
        RUN_TEST_REGIONS=1 ;;
      research/measurement/sofar_matched_feedback.py|research/measurement/test_sofar_matched_feedback.py)
        RUN_TEST_SOFAR_FEEDBACK=1 ;;
      research/measurement/analyze_channel_transition.py|research/measurement/test_channel_transition.py)
        RUN_TEST_CHANNEL_TRANSITION=1; RUN_CHANNEL_EVIDENCE=1 ;;
      research/measurement/analyze_favourable_charging_20261223.py)
        RUN_TEST_FAVOURABLE=1; RUN_FAVOURABLE=1 ;;
      research/measurement/test_favourable_charging_20261223.py) RUN_TEST_FAVOURABLE=1 ;;
      research/measurement/analyze_ari_reproduction_20261223.py)
        RUN_TEST_REPRODUCTION=1; RUN_REPRODUCTION=1 ;;
      research/measurement/test_ari_reproduction_20261223.py) RUN_TEST_REPRODUCTION=1 ;;
      research/measurement/analyze_ari_reproduction_2148_20261223.py)
        RUN_TEST_REPRODUCTION_2148=1; RUN_REPRODUCTION_2148=1 ;;
      research/measurement/test_ari_reproduction_2148_20261223.py) RUN_TEST_REPRODUCTION_2148=1 ;;
      research/measurement/compare_grid_intervals.py|research/measurement/test_compare_grid_intervals.py)
        RUN_TEST_COMPARE=1
        ;;
      research/firmware/assess_v112351_migration.py)
        RUN_TEST_FIRMWARE=1; RUN_FIRMWARE_MIGRATION=1
        ;;
      research/firmware/*.py) RUN_TEST_FIRMWARE=1 ;;
      research/*) : ;;
    esac
  done < <({ git diff --name-only "$DIFF_REF" 2>/dev/null || true; git ls-files --others --exclude-standard; } | sort -u)
fi

if [ "$COMPILE_ALL" = 1 ]; then
  echo "[compile] Python compile check"
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 -m compileall -q research
elif [ "${#CHANGED_RESEARCH_PY[@]}" -gt 0 ]; then
  echo "[compile] Changed research Python files"
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 -m py_compile "${CHANGED_RESEARCH_PY[@]}"
fi

if [ "$RUN_MODELS_DS" = 1 ]; then
  echo "[models] Offline DS/Self-use model deterministic checks"
  python3 research/models/simulate_ds_passive.py --extended > "$TMP/extended.txt"
  cmp "$TMP/extended.txt" research/models/expected/simulate_ds_passive_extended_output.txt
  python3 research/models/simulate_ds_passive.py --active-feedback > "$TMP/active.txt"
  cmp "$TMP/active.txt" research/models/expected/active_feedback_output.txt
  python3 research/models/simulate_ds_passive.py --passive-minimum > "$TMP/minimum.txt"
  cmp "$TMP/minimum.txt" research/models/expected/passive_minimum_output.txt
  python3 research/models/simulate_ds_passive.py --self-use > "$TMP/selfuse.txt"
  cmp "$TMP/selfuse.txt" research/models/expected/selfuse_output.txt
  python3 research/models/simulate_ds_passive.py --channel-state > "$TMP/channel_state.txt"
  cmp "$TMP/channel_state.txt" research/models/expected/simulate_ds_passive_channel_state_output.txt
fi

if [ "$RUN_INVENTORY" = 1 ]; then
  echo "[inventory] Control restriction inventory and cross-layer checks"
  python3 research/measurement/control_restriction_inventory.py > "$TMP/control_restriction_inventory.json"
  python3 - "$TMP/control_restriction_inventory.json" <<'PYINV'
import json, sys
j = json.load(open(sys.argv[1]))
assert j["contract"] == "control_restriction_inventory_v1"
assert j["read_only"] is True and j["physical_control"] is False
assert j["effective_schedule_bounds_by_ems_preset"]["disabled_default_1w"] == {
    "gdes_w": [-1, 1], "blo_w": [-1, 1], "bup_w": [0, 1]}
assert j["effective_schedule_bounds_by_ems_preset"]["documented_local_500w"] == {
    "gdes_w": [-500, 400], "blo_w": [-200, 400], "bup_w": [0, 400]}
checks = j["checks"]
assert checks["disabled_ems_1w_fallback_clips_manual_schedule"]["value"] is True
assert checks["extended_passive_semantics_resolved"]["value"] is False
assert checks["extended_passive_listed_in_firmware_profiles"]["value"] is True
assert checks["extended_passive_firmware_absent_documented"]["value"] is True
assert checks["peak_mode4_ari_identity_hardcoded"]["value"] is False
assert checks["peak_mode4_reviewed_dual_identity_present"]["value"] is True
assert checks["gateway_schedule_abs_cap_wider_than_reviewed_envelope"]["value"] is True
print("  control restriction inventory checks passed")
PYINV
fi

if [ "$RUN_TEST_DS" = 1 ]; then
  echo "[tests] Model/measurement/firmware synthetic invariant tests"
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_ds_passive_invariants.py
fi
if [ "$RUN_TEST_SELFUSE" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_selfuse_invariants.py
fi
if [ "$RUN_TEST_ADAPTIVE" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_adaptive_ems_controller.py
fi
if [ "$RUN_TEST_PEAK" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/models/test_peak_shaving_invariants.py
fi
if [ "$RUN_TEST_CONTROL_AUTHORITY" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_control_authority.py
fi
if [ "$RUN_TEST_STATE_AUTHORITY" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_state_specific_authority.py
fi
if [ "$RUN_TEST_LIVE" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ari_live_operating_point.py
fi
if [ "$RUN_TEST_PRESET" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ari_charging_preset.py
fi
if [ "$RUN_TEST_HISTORICAL" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ari_historical_replay.py
fi
if [ "$RUN_TEST_MANUAL" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ari_manual_dec22.py
fi
if [ "$RUN_TEST_COMPARE" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_compare_grid_intervals.py
fi
if [ "$RUN_TEST_LABOR_MODE4" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_labor_mode4_physical.py
fi
if [ "$RUN_TEST_SELFUSE_BRANCH" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_selfuse_conditional_branch.py
fi
if [ "$RUN_TEST_REGIONS" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ds_regulation_regions.py
fi
if [ "$RUN_TEST_SOFAR_FEEDBACK" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_sofar_matched_feedback.py >/dev/null
fi
if [ "$RUN_TEST_CHANNEL_TRANSITION" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_channel_transition.py
fi
if [ "$RUN_TEST_FAVOURABLE" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_favourable_charging_20261223.py
fi
if [ "$RUN_TEST_REPRODUCTION" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ari_reproduction_20261223.py
fi
if [ "$RUN_TEST_REPRODUCTION_2148" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_ari_reproduction_2148_20261223.py
fi
if [ "$RUN_TEST_INVENTORY" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/measurement/test_control_restriction_inventory.py
fi
if [ "$RUN_TEST_FIRMWARE" = 1 ]; then
  PYTHONPYCACHEPREFIX="$TMP/pycache" python3 research/firmware/test_migration_assessment.py
fi

EVIDENCE_ROOT="${RESEARCH_EVIDENCE_ROOT:-$ROOT/.private-evidence}"
if [ "$RUN_MEASUREMENT_BASIC" = 1 ] || [ "$RUN_CORRELATIONS" = 1 ] || [ "$RUN_PASSIVE_MIN" = 1 ]; then
  echo "[measurement] Preserved-evidence measurement analyzers (when relevant data exists)"
fi
if [ "$RUN_MEASUREMENT_BASIC" = 1 ]; then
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
  else
    echo "  skipped: preserved private evidence directories not present under $EVIDENCE_ROOT"
  fi
fi

if [ "$RUN_CORRELATIONS" = 1 ]; then
  if [ -d "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" ]; then
    python3 research/measurement/analyze_pcc_correlations.py \
      --data-dir "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" \
      --output-dir "$TMP/correlations" >/dev/null
    test -s "$TMP/correlations/pcc_correlation_sync_summary.json"
  else
    echo "  skipped correlation analyzer: E3 state-dependent evidence directory not present"
  fi
fi

if [ "$RUN_PASSIVE_MIN" = 1 ]; then
  if [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261219T085229Z-090729Z" ]; then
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
    echo "  skipped passive-minimum reconstruction: required evidence directories not present"
  fi
fi

if [ "$RUN_LABOR_RC" = 1 ]; then
  if [ -d "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" ]; then
  echo "[5/8] Optional private-evidence: 2026-12-22 Labor R/C/Self-use preservation + analysis"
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
  else
    echo "  skipped Labor R/C experiment: bundle not present"
  fi
fi

if [ "$RUN_CHANNEL_EVIDENCE" = 1 ]; then
  if [ -d "$EVIDENCE_ROOT/latest-manual-experiments-20261222T20261222T175123Z" ] && \
     [ -d "$EVIDENCE_ROOT/latest-manual-experiments-20261222T20261222T182332Z-post-edad858" ]; then
    echo "[channel-transition] Preserved-evidence ARI low-branch/tracking transition analysis"
    python3 research/measurement/analyze_channel_transition.py \
      --evidence-root "$EVIDENCE_ROOT" --output "$TMP/channel_transition.json" >/dev/null
    python3 - "$TMP/channel_transition.json" <<'PYCH'
import json, sys
j = json.load(open(sys.argv[1]))
br = j['dec22_transition_evidence']['request_bracket']
assert br['max_low_pinned_blo_w'] == 209, br
assert br['min_low_to_tracking_trigger_blo_w'] == 250, br
assert br['low_pinned_count'] == 42, br
assert len(j['dec22_transition_evidence']['same_session_transitions']) == 9, br
dc = j['current_dc_supported_bundle']
assert dc is None or (abs(dc['battery_power_w_mean_range'][0] - 200.0) < 0.01
                      and abs(dc['pv1_power_w_mean'] - 187.82165605095543) < 0.1)
print('  channel-transition evidence reproducibility checks passed')
PYCH
  else
    echo "  skipped channel-transition evidence: 2026-12-22 bundles not present"
  fi
fi

if [ "$RUN_SELFUSE" = 1 ]; then
  if [ -d "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" ]; then
    echo "[selfuse] Preserved-evidence Self-use phase/headroom/ARI comparison"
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
  else
    echo "  skipped Self-use phase/asymmetry: Labor R/C bundle not present"
  fi
fi

if [ "$RUN_CONTROL_AUTHORITY" = 1 ]; then
  echo "[control-authority] Preserved-evidence control-authority identification"
  if [ -f "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z/control-audit-snapshot.sqlite" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261222T112700Z-labor-selfuse-rc-load" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z" ]; then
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
fi

if [ "$RUN_STATE_AUTHORITY" = 1 ]; then
  echo "[state-authority] Preserved-evidence state-specific authority correction"
  if [ -f "$EVIDENCE_ROOT/experiment-20261221T201645Z-labor-passive-vs-ari-passive-20261221T202713Z/control-audit-snapshot.sqlite" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ] && \
     [ -d "$EVIDENCE_ROOT/experiment-20261219T144857Z-state-dependent-passive" ]; then
  python3 research/measurement/analyze_state_specific_authority.py \
    --evidence-root "$EVIDENCE_ROOT" \
    --output-dir "$TMP/state-specific" \
    --plots-dir "$TMP/state-specific/plots" >/dev/null
  python3 - "$TMP/state-specific/state_specific_authority_summary.json" "$TMP/state-specific/gdes_independent_changes.csv" <<'PY5'
import csv, json, sys
j = json.load(open(sys.argv[1]))
assert j['correction']['corrected_classification'] == 'B — missing measurements/experiments'
assert set(j['state_matrices']) == {'selfuse', 'passive_pre_trigger_zero_pv',
                                    'passive_post_trigger_zero_pv', 'passive_pv_supported'}
post = j['state_matrices']['passive_post_trigger_zero_pv']['inputs']
for inp in ('gdes_w', 'bup_w', 'q_raw'):
    for out in ('battery_power_w', 'inverter_active_power_total_w', 'pcc_active_power_total_raw_w'):
        assert post[inp][out]['value'] is None
        assert 'unknown' in post[inp][out]['status']
post_blo = post['blo_w']['battery_power_w']['value']
assert abs(post_blo - 0.9961199294532629) < 1e-6
pre = j['state_matrices']['passive_pre_trigger_zero_pv']['inputs']
assert abs(pre['gdes_w']['battery_power_w']['value'] - 0.0017341753716956444) < 1e-6
assert pre['gdes_w']['battery_power_w']['slope_ci95'][0] < 0 < pre['gdes_w']['battery_power_w']['slope_ci95'][1]
assert pre['bup_w']['battery_power_w']['value'] is None
pv = j['state_matrices']['passive_pv_supported']['inputs']
assert abs(pv['blo_w']['battery_power_w']['value'] - 0.9999842554397455) < 1e-6
assert pv['gdes_w']['battery_power_w']['value'] is None
assert pv['bup_w']['battery_power_w']['value'] is None
assert pv['q_raw']['battery_power_w']['value'] is None
fw = j['firmware_counterfactuals']['gdes_with_blo_lower_bound_50_bup_400']
for var in ('v120', 'v112'):
    rows = {r['gdes_w']: r for r in fw[var]}
    assert rows[-100]['zero_feedback_helper_w'] == 50.0 and rows[-100]['zero_feedback_lower_bound_pinned'] is True
    assert rows[100]['zero_feedback_helper_w'] > 50.0
    assert rows[200]['zero_feedback_upper_bound_pinned'] is True
    assert rows[0]['synthetic_feedback_helper_w'] > 50.0
    pin = j['firmware_counterfactuals']['blo_equals_bup_pin'][var]
    assert {r['helper_w'] for r in pin if r['blo_w'] == 100} == {100.0}
sym = j['symbolic_firmware_assessment']
assert sym['gdes_under_active_battery_lower_bound']['answer'].startswith('YES')
assert 'not established' in sym['q_under_zero_pv']['could_provide_independent_control_authority'].lower()
assert 'not authorized/performed' in j['smallest_informative_experiment']['status']
assert len(j['independent_gdes_changes_during_established_blo_tracking']) == 19
assert any(c.get('bup_binding_observed') and c['observed_under_first_setting'].get('battery_power_w') == 400.0
           for c in j['independent_gdes_changes_during_established_blo_tracking'])
rows = list(csv.DictReader(open(sys.argv[2])))
assert len(rows) == 19
assert any(r['gdes_from_w'] == '300.0' and r['blo_w'] == '350.0' and r['bup_w'] == '400.0'
           and r['battery_power_w'] == '400.0' and r['bup_binding_observed'] == 'True' for r in rows)
assert not any(r['state_class'] == 'zero_pv_post_trigger' for r in rows)
print('  state-specific authority correction checks passed')
PY5
  test -s "$TMP/state-specific/plots/04_state_specific_sensitivity_matrices.svg"
  cmp "$TMP/state-specific/plots/04_state_specific_sensitivity_matrices.svg" docs/research/assets/ari-control-authority-20261222/04_state_specific_sensitivity_matrices.svg
  else
    echo "  skipped state-specific authority evidence checks: required bundles not present"
  fi
fi

if [ "$RUN_FIRMWARE_MIGRATION" = 1 ]; then
  echo "[firmware] Preserved-evidence firmware migration reassessment"
  if [ -f "$EVIDENCE_ROOT/firmware-compatibility-20261219/firmware_package_manifest.json" ] && \
     [ -f "$EVIDENCE_ROOT/firmware-compatibility-20261219/firmware_inventory.json" ] && \
     [ -d "$EVIDENCE_ROOT/firmware-analysis-20261222/firmware" ]; then
  python3 research/firmware/assess_v112351_migration.py \
    --manifest "$EVIDENCE_ROOT/firmware-compatibility-20261219/firmware_package_manifest.json" \
    --inventory "$EVIDENCE_ROOT/firmware-compatibility-20261219/firmware_inventory.json" \
    --firmware-root "$EVIDENCE_ROOT/firmware-analysis-20261222/firmware" \
    --output-dir "$TMP/firmware-migration" >/dev/null
  python3 - "$TMP/firmware-migration/firmware_migration_compatibility_summary.json" <<'PY6'
import json, sys
j = json.load(open(sys.argv[1]))
assert len(j['compatibility_matrix']['rows']) == 20
counts = {}
for r in j['compatibility_matrix']['rows']:
    counts[r['classification']] = counts.get(r['classification'], 0) + 1
assert counts['CONFIRMED_COMPATIBLE'] == 1
assert counts['CONFIRMED_INCOMPATIBLE'] == 5
assert counts['UNKNOWN_REQUIREMENT'] == 13
assert counts['PARTIAL_CONFIRMED_FORMAT_UNKNOWN_GENERATION'] == 1
assert j['devices']['inverter_home']['serial_length_chars'] == 14
assert j['devices']['inverter_lab']['serial_length_chars'] == 14
assert j['devices']['inverter_home']['safety_raw_words'] == [1008]
assert j['devices']['inverter_lab']['safety_raw_words'] == [608]
se = j['compatibility_matrix']['serial_format_evidence']
assert se['files']['V112351_ARM']['has_14char_format_string'] is False
assert se['files']['V120005_ARM']['has_14char_format_string'] is True
assert se['files']['V120005_ARM']['has_20char_format_string'] is True
assert j['overall_recommendation'].startswith('NO-GO')
blob = json.dumps(j)
assert 'SP2ES' not in blob and '/home/' not in blob and 'Downloads' not in blob
print('  firmware migration compatibility checks passed')
PY6
  cmp "$TMP/firmware-migration/firmware_migration_compatibility_matrix.csv" docs/research/assets/ari-migration-20261222/firmware_migration_compatibility_matrix.csv
  cmp "$TMP/firmware-migration/sofar_v112351_support_inquiry.txt" docs/research/assets/ari-migration-20261222/sofar_v112351_support_inquiry.txt
  else
    echo "  skipped firmware migration evidence checks: required manifest/inventory/firmware root not present"
  fi
fi

if [ "$RUN_LIVE" = 1 ]; then
  echo "[live] Preserved-evidence ARI live operating-point analysis"
  if compgen -G "$EVIDENCE_ROOT/ari-live-operating-point-*" >/dev/null; then
  LIVE_ARGS=()
  for b in "$EVIDENCE_ROOT"/ari-live-operating-point-*; do
    if [ -f "$b/telemetry/cycles.jsonl.gz" ]; then
      LIVE_ARGS+=(--bundle-dir "$b")
    fi
  done
  if [ "${#LIVE_ARGS[@]}" -gt 0 ]; then
    python3 research/measurement/analyze_ari_live_operating_point.py \
      "${LIVE_ARGS[@]}" --evidence-root "$EVIDENCE_ROOT" \
      --output-dir "$TMP/ari-live" >/dev/null
    python3 - "$TMP/ari-live/summary.json" <<'PY7'
import json, sys
j = json.load(open(sys.argv[1]))
assert j['contract'] == 'ari_live_operating_point_analysis_v1'
assert j['data_window']['n_cycles'] > 0
assert 'candidate_intervals' in j and 'gdes_sensitivity' in j
assert 'state_interval_labor_comparisons' in j
print('  ARI live operating-point analysis smoke check passed')
PY7
  fi
  else
    echo "  skipped ARI live operating-point smoke check: bundle not present"
  fi
fi

if [ "$RUN_PRESET" = 1 ]; then
PRESET_BUNDLE="$EVIDENCE_ROOT/ari-preset-physical-execution-20261222T153458Z"
SUPP_BUNDLE="$EVIDENCE_ROOT/ari-supplemental-window-20261222T150000Z-151600Z-20261222T153631Z"
if [ -f "$PRESET_BUNDLE/telemetry/cycles.jsonl.gz" ] && \
   [ -f "$PRESET_BUNDLE/audit/control-audit.sqlite" ] && \
   [ -f "$SUPP_BUNDLE/telemetry/cycles.jsonl.gz" ] && \
   [ -d "$EVIDENCE_ROOT/experiment-20261219T102453Z-production-snapshot" ]; then
  echo "[7c/8] Optional private-evidence: ARI charging-preset physical execution"
  python3 research/measurement/analyze_ari_charging_preset.py \
    --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/ari-preset" >/dev/null
  python3 - "$TMP/ari-preset/summary.json" <<'PY7C'
import json, sys
j = json.load(open(sys.argv[1]))
assert j['contract'] == 'ari_charging_preset_physical_execution_analysis_v1'
pe = j['preset_execution']
assert pe['outcome'] == 'succeeded'
assert pe['stages_planned'] == 4 and pe['stages_completed'] == 4
assert pe['skipped_or_failed_stages'] == []
assert pe['current_at_snapshot_state']['restoration_obligation_at_snapshot'] is False
assert pe['current_at_snapshot_state']['mode'] == 0
assert pe['current_at_snapshot_state']['gdes_w'] == 0
for st in pe['stages']:
    assert st['raw_words_match_expected'] is True
    assert st['command_readback_match'] is True
assert pe['stages'][3]['response_stable_cycles'] == 5
new100 = j['new_preset_operating_points']['100']['metrics']
orig100 = j['original_manual_operating_points']['100']['metrics']
assert abs(new100['battery1_power']['mean'] - 100.0) < 1e-6
assert abs(new100['inverter_active_power_total']['mean'] - (-83.8554)) < 0.01
assert abs(new100['pcc_active_power_total']['mean'] - (-155.7831)) < 0.01
assert abs(new100['residual_p_w']['mean'] - 16.1446) < 0.01
assert abs(orig100['inverter_active_power_total']['mean'] - (-82.5659)) < 0.01
assert abs(orig100['pcc_active_power_total']['mean'] - (-153.2337)) < 0.01
assert abs(orig100['residual_p_w']['mean'] - 17.4296) < 0.01
assert pe['stages'][2]['settled_tail_to_next_command_s'] < 1.0
assert pe['stages'][3]['command_to_next_command_s'] > 120.0
assert j['classification']['A_register_settings_reproduced']['result'] is True
assert j['classification']['F_desired_independent_physical_energy_balance']['achieved'] is False
assert j['diagnostics']['preset_window']['fault_words_all_zero'] is True
assert j['diagnostics']['preset_window']['battery_current_limits_distinct'][0]['decoded']['battery_charge_current_limit'] == 1.33
print('  ARI charging-preset physical execution checks passed')
PY7C
else
  echo "  skipped ARI charging-preset smoke check: bundle not present"
fi
fi

if [ "$RUN_HISTORICAL" = 1 ]; then
if [ -f "$PRESET_BUNDLE/telemetry/cycles.jsonl.gz" ] && \
   [ -f "$PRESET_BUNDLE/audit/control-audit.sqlite" ] && \
   [ -f "$SUPP_BUNDLE/telemetry/cycles.jsonl.gz" ] && \
   [ -d "$EVIDENCE_ROOT/ari-live-operating-point-20261222T145520Z" ]; then
  echo "[7d/8] Optional private-evidence: ARI historical chronology and timing"
  python3 research/measurement/analyze_ari_historical_replay.py \
    --output "$TMP/ari-historical-replay.json" >/dev/null
  python3 - "$TMP/ari-historical-replay.json" <<'PY7D'
import json, sys
j = json.load(open(sys.argv[1]))
assert j['contract'] == 'ari_historical_replay_analysis_v1'
orig = j['original_manual_session']
assert len(orig['commands']) == 12
assert abs(orig['command_to_command_total_hold_s'] - 1004.233) < 1e-6
assert abs(orig['commands'][7]['command_to_command_s'] - 434.324) < 1e-6
assert abs(orig['commands'][8]['command_to_command_s'] - 433.672) < 1e-6
assert orig['commands'][7]['windows']['complete_settled_interval']
assert len(j['automated_preset_timing']['matched_points']) == 3
assert j['automated_preset_timing']['matched_points']['150']['preset_settled_tail_to_next_s'] < 1.0
assert 'SET' not in j['firmware_timing_report']
assert len(j['historical_replay_preset_plan']['stages']) == 9
print('  ARI historical chronology analysis checks passed')
PY7D
else
  echo "  skipped ARI historical chronology smoke check: bundles not present"
fi
fi

if [ "$RUN_MANUAL" = 1 ] || [ "$RUN_ADAPTIVE_REPLAY" = 1 ]; then
  MANUAL_B1="$EVIDENCE_ROOT/latest-manual-experiments-20261222T20261222T175123Z"
  MANUAL_B2="$EVIDENCE_ROOT/latest-manual-experiments-20261222T20261222T182332Z-post-edad858"
  if [ -d "$MANUAL_B1" ] && [ -d "$MANUAL_B2" ]; then
    if [ "$RUN_MANUAL" = 1 ]; then
      echo "[manual] Preserved-evidence latest Dec22 manual experiments"
  python3 research/measurement/analyze_ari_manual_dec22.py \
    --bundle "$MANUAL_B1" --bundle "$MANUAL_B2" \
    --output "$TMP/manual-dec22.json" >/dev/null
  python3 - "$TMP/manual-dec22.json" <<'PY8'
import json, sys
j = json.load(open(sys.argv[1]))
assert j["contract"] == "ari_manual_dec22_analysis_v1"
assert j["data_window"]["ari_cycles"] == 15366
assert j["data_window"]["labor_cycles"] == 13189
slope = j["post_trigger_gdes"]["within_group_slope_span_ge_100w"]
assert slope["battery_power_w"]["slope"] == 0.0
assert abs(slope["pcc_active_power_total_raw_w"]["slope"]) < 0.02
ss = j["tracking_model"]["duration_ge_12s"]["battery_vs_blo"]
assert abs(ss["slope"] - 1.0) < 0.005
assert j["audit_inventory"]["restoration"]["active_in_progress_sessions"][0][
    "session_id"].startswith("3e9180ff")
latest = {s["session_id"][:8]: s for s in j["latest_post_edaf858_sessions"]}
assert set(latest) == {"e1a69fb2", "586fe4c4", "3e9180ff"}
assert latest["e1a69fb2"]["status"] == "ended_after_physical_restoration"
assert latest["586fe4c4"]["status"] == "ended_after_physical_restoration"
assert latest["3e9180ff"]["status"] == "in_progress"
lab = j["labor_passive_50w"]
assert len(lab) == 2 and abs(lab[1]["pcc_import_w"]["mean"]) <= 0.01
print("  latest manual experiment analysis checks passed")
PY8
    fi
    if [ "$RUN_ADAPTIVE_REPLAY" = 1 ]; then
      echo "[adaptive] Preserved-evidence adaptive EMS shadow replay"
  python3 research/models/adaptive_ems_controller.py --replay-evidence \
    "$MANUAL_B1" "$MANUAL_B2" --output "$TMP/shadow-replay.json" >/dev/null
  python3 - "$TMP/shadow-replay.json" <<'PY8B'
import json, sys
j = json.load(open(sys.argv[1]))
assert j["read_only"] is True and j["physical_control"] is False
assert j["passive_intervals_ari"] > 0
assert j["observer_agreements_passive"] > 100
assert j["contract"] == "adaptive_ems_shadow_replay_v1"
print("  adaptive EMS shadow replay sweep passed")
PY8B
    fi
  else
    echo "  skipped latest manual experiment/adaptive EMS checks: bundles not present"
  fi
fi

if [ "$RUN_LABOR_MODE4" = 1 ]; then
LABOR_HANDOVER_BUNDLE="$EVIDENCE_ROOT/labor-handover-evidence-20261223T141459Z"
if [ -f "$LABOR_HANDOVER_BUNDLE/SHA256SUMS" ] && \
   [ -f "$LABOR_HANDOVER_BUNDLE/audit/control-audit.sqlite" ] && \
   [ -f "$LABOR_HANDOVER_BUNDLE/telemetry/labor/cycles.jsonl.gz" ]; then
  echo "[7f/8] Optional private-evidence: 2026-12-23 Labor physical handover bundle"
  (cd "$LABOR_HANDOVER_BUNDLE" && sha256sum -c SHA256SUMS >/dev/null)
  python3 research/measurement/analyze_labor_mode4_physical.py \
    --evidence-dir "$LABOR_HANDOVER_BUNDLE" \
    --output "$TMP/labor-mode4-physical.json" >/dev/null
  python3 - "$TMP/labor-mode4-physical.json" <<'PY9'
import json, sys
j = json.load(open(sys.argv[1]))
assert j["contract"] == "labor_mode4_physical_analysis_v1"
assert j["read_only"] is True and j["physical_control"] is False
inv = j["audit_inventory"]
assert inv["sessions_total"] == 10
assert inv["active_in_progress_sessions"] == []
assert inv["physical_transmissions"] == 9
assert inv["readback_verified"] == 9
assert inv["readback_mismatches"] == 0 and inv["uncertain_outcomes"] == 0
assert [m["value"] for m in j["mode_transitions"]] == [
    0, 3, 0, 4, 3, 4, 3, 0, 3, 4]
assert j["final_mode_readback"]["value"] == 4
assert j["threshold_0x1130_readback_present"] is False
cmp = j["comparisons"]
p200 = cmp["peak_mode4_load200_minus_self_use_load200"]
assert abs(p200["battery1_power"]["delta_mean"] - 0.7227) < 0.02
assert abs(p200["inverter_active_power_total"]["delta_mean"] - (-0.1222)) < 0.02
p260 = cmp["peak_post_restore_load260_minus_self_use_load260"]
assert abs(p260["battery1_power"]["delta_mean"] - (-1.7036)) < 0.02
blo = cmp["passive_127_400_minus_passive_63_400"]
assert abs(blo["battery1_power"]["delta_mean"] - 54.133) < 0.02
assert abs(blo["pcc_active_power_total"]["delta_mean"] - (-53.3989)) < 0.02
seg = j["segments"]["passive_127_400_1411"]["metrics"]
assert abs(seg["battery1_power"]["mean"] - 117.75) < 0.01
assert abs(seg["pcc_import_w"]["mean"] - 54.25) < 0.01
print("  Labor physical mode/schedule evidence checks passed")
PY9
else
  echo "  skipped Labor physical handover bundle check: bundle not present"
fi
fi

if [ "$RUN_FAVOURABLE" = 1 ]; then
  FAV_BUNDLE="$EVIDENCE_ROOT/observation-20261223T2031Z-ari-favourable-charging"
  FAV_CONTEXT="$EVIDENCE_ROOT/observation-20261223T2031Z-ari-context-1500Z-1945Z"
  if [ -f "$FAV_BUNDLE/telemetry/cycles.jsonl.gz" ] && \
     [ -f "$FAV_BUNDLE/emonio-recording-20261223T203306Z/measurements.csv" ] && \
     [ -f "$FAV_CONTEXT/SHA256SUMS" ]; then
    echo "[favourable-20261223] Preserved-evidence observation, Emonio, context and historical comparison"
    (cd "$FAV_BUNDLE" && sha256sum -c SHA256SUMS >/dev/null)
    (cd "$FAV_CONTEXT" && sha256sum -c SHA256SUMS >/dev/null)
    FAV_FOLLOWUP="$EVIDENCE_ROOT/observation-20261223T2031Z-ari-favourable-charging-followup-20261223T205340Z"
    if [ -f "$FAV_FOLLOWUP/SHA256SUMS" ]; then
      (cd "$FAV_FOLLOWUP" && sha256sum -c SHA256SUMS >/dev/null)
    fi
    python3 research/measurement/analyze_favourable_charging_20261223.py \
      --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/favourable" >/dev/null
    python3 - "$TMP/favourable/summary.json" <<'PYFAV'
import json, sys
j = json.load(open(sys.argv[1]))
assert j['contract'] == 'ari_favourable_charging_observation_20261223_v1'
assert j['read_only'] is True and j['physical_control'] is False
m = j['observation']['metrics']
assert m['n_cycles'] == 810
assert abs(m['metrics']['battery1_power']['mean'] - 100.0) < 1e-9
assert abs(m['metrics']['inverter_active_power_total']['mean'] - (-86.6049)) < 0.01
assert abs(m['metrics']['pcc_active_power_total']['mean'] - (-159.9877)) < 0.01
assert m['metrics']['pv1_power']['mean'] == 0.0
assert abs(m['derived']['residual_p_bat_plus_inv_minus_pv_w'] - 13.3951) < 0.01
assert abs(m['derived']['battery_vi_w'] - 103.7979) < 0.01
assert abs(m['energy_wh']['battery1_power']['energy_wh_rectangular_over_span'] - 17.1229) < 0.01
assert m['phase_estimates']['estimated_apparent_total_va'] > 7300
assert j['emonio']['recording_snapshot']['covers_2031z_observation'] is False
assert j['emonio']['recording_snapshot']['n_valid'] == 80
op = j['emonio']['operator_snapshot_check']
assert abs(op['active_difference_sofar_import_minus_emonio_w'] - 151.1358) < 1e-6
assert abs(op['equivalent_phase_angle_deg_at_operator_q'] - 0.995) < 0.001
ov = j['emonio']['overlap_comparison']['total']
assert abs(ov['active_difference_emonio_minus_sofar_import_w'] - (-140.4002)) < 0.01
assert abs(ov['equivalent_phase_angle_deg_at_emonio_q'] - (-0.9473)) < 0.001
assert abs(j['emonio']['overlap_comparison']['scale']['emonio_over_sofar_apparent_ratio'] - 1.1553) < 0.001
hist = j['identical_schedule_history']
if hist['summary']['dec22_total'] == 15:
    assert hist['summary']['dec22_tracking_100w'] == 12
    assert hist['summary']['dec22_low_branch'] == 3
    ta = hist['summary']['trigger_association']
    assert ta['tracking_with_high_blo_since_mode3_entry'] == 13
    assert ta['low_with_high_blo_since_mode3_entry'] == 0
low = [x for x in hist['dec22_historical_intervals'] if x['outcome'] == 'low_branch']
if low:
    assert {x['window_start_utc'][11:19] for x in low} == {'16:35:26', '17:00:32', '18:12:40'}
ctx = j['context']
assert ctx['pv1_power_transitions'][0]['time_utc'] == '2026-12-23T15:05:25.719597+00:00'
assert ctx['pv1_power_transitions'][1]['time_utc'] == '2026-12-23T17:15:49.843020+00:00'
assert j['energy']['interpretation']['no_net_energy_gain_claimed'] is True
print('  favourable-charging observation reproducibility checks passed')
PYFAV
  else
    echo "  skipped favourable-charging observation check: private bundles not present"
  fi
fi

if [ "$RUN_REPRODUCTION" = 1 ]; then
  REPRO_BUNDLE="$EVIDENCE_ROOT/observation-20261223T2115Z-ari-reproduction"
  FAV_REF_BUNDLE="$EVIDENCE_ROOT/observation-20261223T2031Z-ari-favourable-charging"
  if [ -f "$REPRO_BUNDLE/SHA256SUMS" ] && [ -f "$FAV_REF_BUNDLE/SHA256SUMS" ]; then
    echo "[reproduction-20261223] Preserved-evidence restoration and direct re-apply reproduction"
    (cd "$REPRO_BUNDLE" && sha256sum -c SHA256SUMS >/dev/null)
    python3 research/measurement/analyze_ari_reproduction_20261223.py \
      --evidence-root "$EVIDENCE_ROOT" \
      --bundle observation-20261223T2115Z-ari-reproduction \
      --reference-bundle observation-20261223T2031Z-ari-favourable-charging \
      --output-dir "$TMP/reproduction" >/dev/null
    python3 - "$TMP/reproduction/summary.json" <<'PYREPRO'
import json, sys
j = json.load(open(sys.argv[1]))
assert j['contract'] == 'ari_reproduction_20261223_v1'
assert j['read_only'] is True and j['physical_control'] is False
a = j['assessment']
assert a['mode_between_sessions'] == '3'
assert a['restoration_mode_unchanged'] is True
assert a['new_session_physical_command_count'] == 1
assert a['new_session_high_blo_command_count'] == 0
assert a['battery_returned_to_zero_power_state'] is True
assert a['zero_schedule_battery_power_all_zero'] is True
assert a['battery_restored_to_100w_after_apply'] is True
assert a['idle_battery_power_cycle_count'] == 76
el = j['transition']['elapsed']
assert abs(el['restore_readback_to_apply_readback_s'] - 70.666) < 1e-3
assert abs(el['restore_readback_to_zero_battery_s'] - 2.35) < 1e-3
assert abs(el['apply_readback_to_100w_battery_s'] - 2.416) < 1e-3
assert abs(el['prior_high_blo_readback_to_new_apply_s'] - 2871.796) < 1e-2
w = j['windows']
assert w['reference_settled_120s']['metrics']['battery1_power']['mean'] == 100.0
assert w['reproduction_settled_120s']['metrics']['battery1_power']['mean'] == 100.0
assert w['zero_schedule_idle']['metrics']['battery1_power']['mean'] == 0.0
assert j['emonio_snapshot']['covers_new_reproduction_2115z'] is False
assert j['emonio_snapshot']['last_record_utc'].startswith('2026-12-23T20:53:08')
hist = j['direct_schedule_history_review']
assert hist['all_target_transitions_count'] == 17
assert hist['direct_zero_schedule_to_target_count'] == 1
assert hist['direct_zero_schedule_to_target_without_prior_high_blo_count'] == 0
assert hist['target_without_prior_high_blo_count'] == 3
assert hist['can_distinguish_persistent_activation_from_direct_step'] is False
print('  restoration/direct-reapply reproduction checks passed')
PYREPRO
  else
    echo "  skipped restoration/direct-reapply reproduction check: private bundles not present"
  fi
fi

if [ "$RUN_REPRODUCTION_2148" = 1 ]; then
  REPRO2148_BUNDLE="$EVIDENCE_ROOT/observation-20261223T2148Z-ari-reproduction"
  if [ -f "$REPRO2148_BUNDLE/SHA256SUMS" ]; then
    echo "[reproduction-2148-20261223] Preserved-evidence Bup=300 reproduction, chronology and screenshot geometry"
    (cd "$REPRO2148_BUNDLE" && sha256sum -c SHA256SUMS >/dev/null)
    python3 research/measurement/analyze_ari_reproduction_2148_20261223.py \
      --evidence-root "$EVIDENCE_ROOT" --output-dir "$TMP/reproduction2148" >/dev/null
    python3 - "$TMP/reproduction2148/summary.json" <<'PYREPRO2148'
import json, sys
j = json.load(open(sys.argv[1]))
assert j['contract'] == 'ari_reproduction_2148_20261223_v1'
assert j['read_only'] is True and j['physical_control'] is False
aux = j['auxiliary']
assert aux['mode_values_observed'] == ['3']
assert aux['mode_changes_since_2015'] == [{'time_utc': '2026-12-23T20:15:00.319194+00:00', 'mode': 3}]
assert len(j['chronology']['sessions']) == 3
assert [c['proposed_value'] for c in j['chronology']['physical_commands'][-4:]] == [
    {'blo_w': 0, 'bup_w': 0, 'gdes_w': 0},
    {'blo_w': 100, 'bup_w': 400, 'gdes_w': 0},
    {'blo_w': 0, 'bup_w': 0, 'gdes_w': 0},
    {'blo_w': 100, 'bup_w': 300, 'gdes_w': 0}]
t = j['key_transitions']
assert t['intermediate_5c1b_apply_0_100_400']['first_100w_battery']['battery_power_w'] == 100.0
assert abs(t['intermediate_5c1b_apply_0_100_400']['first_100w_battery']['dt_s'] - 2.435) < 1e-3
assert t['new_06634157_apply_0_100_300']['readback_raw_words'] == [0, 0, 0, 100, 0, 300]
assert t['new_06634157_apply_0_100_300']['readback_match'] is True
assert t['new_06634157_apply_0_100_300']['first_100w_battery']['battery_power_w'] == 100.0
assert abs(t['new_06634157_apply_0_100_300']['first_100w_battery']['dt_s'] - 2.452) < 1e-3
w = j['windows']
assert w['reproduction_2148_settled']['n_cycles'] == 122
assert w['reproduction_2148_settled']['metrics']['battery1_power']['mean'] == 100.0
assert w['reproduction_2148_settled']['metrics']['pv1_power']['mean'] == 0.0
assert abs(w['reproduction_2148_settled']['derived']['residual_p_bat_plus_inv_minus_pv_w'] - 17.377) < 0.01
cases = j['three_reproduction_comparison']['summary']
assert all(cases[k]['battery_power_w'] == 100.0 for k in cases)
assert cases['2148_direct_restore_bup300']['schedule'] == {'gdes_w': 0, 'blo_w': 100, 'bup_w': 300}
geo = j['screenshot_geometry']
assert abs(geo['2031']['difference_sofar_import_minus_emonio_active_w'] - 151.1358) < 1e-6
assert abs(geo['2148']['difference_sofar_import_minus_emonio_active_w'] - 150.9996) < 1e-6
assert abs(geo['2148']['equivalent_phase_angle_deg_at_emonio_q'] - 1.024025) < 1e-5
assert abs(geo['comparison']['difference_2148_minus_2031_w'] - (-0.1362)) < 1e-5
assert j['evidence']['emonio']['snapshots'][0]['covers_2148z'] is False
assert j['evidence']['emonio']['snapshots'][0]['last_record_utc'].startswith('2026-12-23T20:53:08')
print('  2148 reproduction chronology/geometry checks passed')
PYREPRO2148
  else
    echo "  skipped 2148 reproduction check: private bundle not present"
  fi
fi

echo "[hygiene] Research script path hygiene check"
if grep -RInE '/home/|/Users/|192\.168\.|Downloads' research --exclude='verify_research.sh'; then
  echo "ERROR: workstation-specific path detected in research/" >&2
  exit 1
fi
echo "Research validation passed."
