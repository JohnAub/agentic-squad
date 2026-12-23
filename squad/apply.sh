#!/usr/bin/env bash
# Install the rendered squad: every existing bot gets its SOUL.md, the repo gets its labels.
# Bots that don't exist yet are listed: the foreman offers them, the owner accepts the cards.
# Run on the server, as orca, after render.sh. Idempotent.
set -euo pipefail
if [[ -n "${SQUAD_REGISTRY:-}" ]]; then
  : "${SQUAD_HOME:?explicit project home required}"
fi
OUT="${SQUAD_HOME:-$HOME/.squad}"
[[ ! -f "$OUT/../state.json" ]] || { echo "Use squad sync for a registered product" >&2; exit 1; }
BOTS="${ORCA_BOTS_DIR:-$HOME/.orca/bots}"
[ -d "$OUT/bots" ] || { echo "apply.sh: nothing rendered in $OUT, run render.sh first" >&2; exit 1; }
repo="$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["repo"])' "$OUT/project.yaml")"

export SQUAD_HOME="$OUT" PYTHONDONTWRITEBYTECODE=1
python3 "$(dirname "$0")/reference.py" "$(cat "$OUT/clone")" verify
missing=()
for dir in "$OUT"/bots/*/; do
  name="$(basename "$dir")"
  if [ -d "$BOTS/$name" ]; then
    dest="$BOTS/$name"
    [[ "$(realpath "$dest")" == "$dest" && ! -L "$dest/SOUL.md" && ! -L "$dest/.squad-owner" ]] || exit 1
    [[ ! -e "$dest/.squad-owner" || "$(cat "$dest/.squad-owner")" == "$repo" ]] || exit 1
    echo "$repo" > "$dest/.squad-owner"
    install -m 600 "$dir/SOUL.md" "$dest/SOUL.md"
    echo "✅ SOUL installed: $name"
  else
    missing+=("$name")
  fi
done

python3 - "$OUT/labels.yaml" <<'PY' | while IFS=$'\t' read -r name color desc; do
import sys, yaml
for l in yaml.safe_load(open(sys.argv[1]))["labels"]:
    print(f'{l["name"]}\t{l["color"]}\t{l["description"]}')
PY
  gh label create "$name" -R "$repo" --color "$color" --description "$desc" --force >/dev/null
  echo "🏷️  label: $name"
done

if [ ${#missing[@]} -gt 0 ]; then
  echo "⏳ bots to create first: ${missing[*]}"
  exit 2
fi
echo "Squad applied to $repo."
