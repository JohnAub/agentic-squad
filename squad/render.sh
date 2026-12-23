#!/usr/bin/env bash
# Refresh the reference clone and render the squad into ~/.squad (run on the server, as orca).
# Usage: render.sh [<repo-clone>]   (default: the clone named in ~/.squad/clone)
set -euo pipefail
if [[ -n "${SQUAD_REGISTRY:-}" ]]; then
  : "${SQUAD_HOME:?explicit project home required}"
fi
KIT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${SQUAD_HOME:-$HOME/.squad}"
[[ ! -f "$OUT/../state.json" ]] || { echo "Use squad sync for a registered product" >&2; exit 1; }
CLONE="${1:-$(cat "$OUT/clone" 2>/dev/null || true)}"
[ -n "$CLONE" ] && [ -d "$CLONE/.git" ] || { echo "render.sh: give the path of the repo clone" >&2; exit 1; }
export SQUAD_HOME="$OUT" PYTHONDONTWRITEBYTECODE=1
python3 "$KIT/squad/reference.py" "$CLONE" refresh
python3 "$KIT/squad/render.py" --project "$CLONE" --out "$OUT" --kit "$KIT"
