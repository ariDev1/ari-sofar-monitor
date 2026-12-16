#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# Configuration-owned paths also resolve against config.toml's directory;
# changing to ROOT is a secondary defensive measure for operator convenience.
cd "$ROOT"
if [[ ! -f "$ROOT/config.toml" ]]; then
    echo "Missing private config.toml. Copy config.example.toml and configure locally." >&2
    exit 2
fi
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    python3 -m venv "$ROOT/.venv"
fi
if [[ ! -x "$ROOT/.venv/bin/ari-sofar" ]] || ! cmp -s "$ROOT/pyproject.toml" "$ROOT/.venv/.sofar-pyproject"; then
    "$ROOT/.venv/bin/python" -m pip install -e "$ROOT[solarman,rtu]"
    cp "$ROOT/pyproject.toml" "$ROOT/.venv/.sofar-pyproject"
fi
exec "$ROOT/.venv/bin/python" -m ari_sofar.cli --config "$ROOT/config.toml" serve "$@"
