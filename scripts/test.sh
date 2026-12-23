#!/usr/bin/env bash
# Risk-based local test entry points. Never contacts hardware or production
# config/databases. Uses pytest-xdist for the full suite when installed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
mode="${1:-changed}"
if [[ $# -gt 0 ]]; then shift; fi

case "$mode" in
  changed)
    exec "$PY" "$ROOT/scripts/changed_checks.py" "$@"
    ;;
  docs)
    git diff --check
    exec "$PY" "$ROOT/scripts/verify_docs.py" "$@"
    ;;
  research)
    exec bash "$ROOT/research/verify_research.sh" "$@"
    ;;
  fast)
    # Fast control/config smoke subset (no browser/server lifecycle).
    exec "$PY" -m pytest -q \
      tests/test_multidevice_control.py \
      tests/test_interactive_control.py \
      tests/test_control_recovery.py \
      tests/test_command_phase6.py \
      tests/test_devices.py "$@"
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
    exec "$PY" -m pytest -q "$@"
    ;;
  unit)
    exec "$PY" -m pytest -q --ignore-glob='tests/*browser*.py' "$@"
    ;;
  full)
    workers="${PYTEST_WORKERS:-auto}"
    if [[ "$workers" != "0" ]] && "$PY" -c 'import xdist' >/dev/null 2>&1; then
      exec "$PY" -m pytest -q -n "$workers" --dist loadfile "$@"
    fi
    exec "$PY" -m pytest -q "$@"
    ;;
  *)
    echo "Usage: scripts/test.sh {changed|docs|research|fast|control|targeted <pytest args>|unit|full} [args]" >&2
    exit 2
    ;;
esac
