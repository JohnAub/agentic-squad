#!/usr/bin/env bash
set -euo pipefail
export SQUAD_HOME="${SQUAD_HOME:-$HOME/.squad}"
exec python3 -B "$(dirname "$0")/update.py" "$@"
