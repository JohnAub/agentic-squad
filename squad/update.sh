#!/usr/bin/env bash
set -euo pipefail
if [[ -n "${SQUAD_REGISTRY:-}" ]]; then
  : "${SQUAD_HOME:?explicit project home required}"
fi
export SQUAD_HOME="${SQUAD_HOME:-$HOME/.squad}"
exec python3 -B "$(dirname "$0")/update.py" "$@"
