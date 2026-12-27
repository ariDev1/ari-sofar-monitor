#!/usr/bin/env bash
# Risk-based local test entry points (three validation levels).
# Level 1 focused: fast targeted iteration; Level 2 component: affected-component
# regression; Level 3 release: complete regression + browser validation ONLY
# with explicit operator approval. Never contacts hardware, production
# config/databases or services.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
mode="${1:-component}"
if [[ $# -gt 0 ]]; then shift; fi

resolve_release_workers() {
  local raw="${PYTEST_WORKERS:-2}"
  if [[ "$raw" == "auto" ]]; then
    raw=2
  fi
  if ! [[ "$raw" =~ ^[0-9]+$ ]] || [[ "$raw" -lt 1 ]]; then
    echo "Invalid PYTEST_WORKERS='${raw}'; use an integer from 1 to 4." >&2
    return 2
  fi
  if [[ "$raw" -gt 4 ]]; then
    echo "Refusing PYTEST_WORKERS='${raw}': full release validation is capped at 4 conservative workers." >&2
    return 2
  fi
  printf '%s\n' "$raw"
}

run_full_release() {
  local release_args=("$@")
  local approved=0
  for arg in "${release_args[@]}"; do
    case "$arg" in
      --approve-full-regression|--operator-approved)
        approved=1
        ;;
    esac
  done
  if [[ "${ARI_FULL_REGRESSION_APPROVED:-}" == "1" ||
        "${ARI_FULL_REGRESSION_APPROVED:-}" == "yes" ||
        "${ARI_FULL_REGRESSION_APPROVED:-}" == "true" ]]; then
    approved=1
  fi
  if [[ "$approved" != "1" ]]; then
    echo "Full regression requires explicit operator approval." >&2
    echo "Use: ARI_FULL_REGRESSION_APPROVED=1 scripts/test.sh release" >&2
    echo "(or pass --approve-full-regression). Use focused/component otherwise." >&2
    return 77
  fi

  local filtered_args=()
  for arg in "${release_args[@]}"; do
    case "$arg" in
      --approve-full-regression|--operator-approved) ;;
      -n|-n*|--numprocesses|--numprocesses=*|--dist|--dist=*)
        echo "Refusing ad-hoc parallel override '${arg}'; release workers are controlled by PYTEST_WORKERS (default 2, max 4)." >&2
        return 2
        ;;
      *) filtered_args+=("$arg") ;;
    esac
  done

  local workers
  workers="$(resolve_release_workers)"

  local lock_file="${ARI_FULL_REGRESSION_LOCK_FILE:-${TMPDIR:-/tmp}/ari-sofar-monitor-full-regression.lock}"
  mkdir -p "$(dirname "$lock_file")"
  exec 9>"$lock_file"
  if ! flock -n 9; then
    echo "Another full regression run is already active (lock: $lock_file); refusing concurrent execution." >&2
    return 75
  fi

  if ! "$PY" -c 'import xdist' >/dev/null 2>&1; then
    echo "pytest-xdist is required for full release validation. Install development dependencies with: $PY -m pip install -e '.[test]'" >&2
    return 3
  fi

  if [[ ${#filtered_args[@]} -gt 0 ]]; then
    exec "$PY" -m pytest -q -n "$workers" --dist loadfile --max-worker-restart=0 "${filtered_args[@]}"
  fi
  exec "$PY" -m pytest -q -n "$workers" --dist loadfile --max-worker-restart=0
}

run_fast_smoke() {
  # Fast control/config smoke subset (no browser/server lifecycle).
  exec "$PY" -m pytest -q \
    tests/test_multidevice_control.py \
    tests/test_interactive_control.py \
    tests/test_control_recovery.py \
    tests/test_command_phase6.py \
    tests/test_devices.py "$@"
}

reject_blank_test_args() {
  local label="$1"
  shift
  local arg
  for arg in "$@"; do
    if [[ -z "${arg//[[:space:]]/}" ]]; then
      echo "Empty or whitespace-only test argument for '${label}'; refusing to run unrestricted pytest." >&2
      return 2
    fi
  done
}

run_component() {
  local component_args=("$@")
  local approved=0
  local lower=""
  for arg in "${component_args[@]}"; do
    case "$arg" in
      --approve-component-regression|--approve-component|--operator-approved)
        approved=1
        ;;
    esac
  done
  lower="${ARI_COMPONENT_REGRESSION_APPROVED:-}"
  lower="${lower,,}"
  if [[ "$lower" == "1" || "$lower" == "yes" || "$lower" == "true" ]]; then
    approved=1
  fi
  lower="${ARI_COMPONENT_APPROVED:-}"
  lower="${lower,,}"
  if [[ "$lower" == "1" || "$lower" == "yes" || "$lower" == "true" ]]; then
    approved=1
  fi
  if [[ "$approved" != "1" ]]; then
    echo "Component regression requires explicit operator approval." >&2
    echo "Use: ARI_COMPONENT_REGRESSION_APPROVED=1 scripts/test.sh component" >&2
    echo "(or pass --approve-component-regression). Use focused/targeted otherwise." >&2
    return 77
  fi
  local filtered_args=()
  for arg in "${component_args[@]}"; do
    case "$arg" in
      --approve-component-regression|--approve-component|--operator-approved) ;;
      *) filtered_args+=("$arg") ;;
    esac
  done
  exec "$PY" "$ROOT/scripts/changed_checks.py" "${filtered_args[@]}"
}

case "$mode" in
  focused)
    # Level 1: explicit focused tests, or the quick control/config smoke subset.
    if [[ $# -gt 0 ]]; then
      reject_blank_test_args focused "$@" || exit 2
      exec "$PY" -m pytest -q "$@"
    fi
    run_fast_smoke
    ;;
  fast)
    # Compatibility alias for the quick focused control/config smoke subset.
    reject_blank_test_args fast "$@" || exit 2
    run_fast_smoke "$@"
    ;;
  component|changed)
    # Level 2: affected-component tests selected from changed/untracked files;
    # requires explicit operator approval for each run.
    run_component "$@"
    ;;
  release|full)
    # Level 3: complete regression + browser validation; requires operator
    # approval, pytest-xdist, capped workers and a single-run lock.
    run_full_release "$@"
    ;;
  docs)
    git diff --check
    exec "$PY" "$ROOT/scripts/verify_docs.py" "$@"
    ;;
  research)
    exec bash "$ROOT/research/verify_research.sh" "$@"
    ;;
  control)
    exec "$PY" -m pytest -q \
      tests/test_multidevice_control.py \
      tests/test_interactive_control.py \
      tests/test_commissioning_baseline.py \
      tests/test_control_recovery.py \
      tests/test_command_phase6.py \
      tests/test_devices.py \
      tests/test_unbalanced_support_physical.py \
      tests/test_authorization_integration.py "$@"
    ;;
  targeted)
    if [[ $# -eq 0 ]]; then
      echo "targeted requires at least one pytest path/node argument; refusing to run unrestricted pytest." >&2
      exit 2
    fi
    reject_blank_test_args targeted "$@" || exit 2
    has_selector=0
    for arg in "$@"; do
      if [[ "$arg" != -* ]]; then
        has_selector=1
        break
      fi
    done
    if [[ "$has_selector" != "1" ]]; then
      echo "targeted requires at least one pytest path/node argument; refusing to run unrestricted pytest." >&2
      exit 2
    fi
    exec "$PY" -m pytest -q "$@"
    ;;
  unit)
    if [[ $# -gt 0 ]]; then
      reject_blank_test_args unit "$@" || exit 2
    fi
    exec "$PY" -m pytest -q --ignore-glob='tests/*browser*.py' "$@"
    ;;
  *)
    echo "Usage: scripts/test.sh {focused|component|release|changed|docs|research|fast|control|targeted <pytest args>|unit|full} [args]" >&2
    exit 2
    ;;
esac
