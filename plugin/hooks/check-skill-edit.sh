#!/usr/bin/env bash
# Claude Code hook. PostToolUse: after Claude edits a skill, agent, command or plugin manifest, lint the
# references in the changed files and hand any finding back to Claude (exit 2) so it fixes them itself.
# Stop: pass --stop to check every changed file before Claude finishes its turn.
set -u
input=$(cat)
field() { printf '%s' "$input" | python3 -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null; }

if [ "${1:-}" = "--stop" ]; then
  [ "$(field 'd.get("stop_hook_active", False)')" = "True" ] && exit 0   # already blocked once: let it stop
  dir=$(field 'd.get("cwd", "")')
else
  file=$(field 'd.get("tool_input", {}).get("file_path", "")')
  case "$file" in
    *SKILL.md|*/agents/*.md|*/commands/*.md|*/plugin.json|*/marketplace.json) dir=$(dirname "$file") ;;
    *) exit 0 ;;
  esac
fi
root=$(git -C "${dir:-.}" rev-parse --show-toplevel 2>/dev/null) || exit 0

if command -v skillmap >/dev/null 2>&1; then run=(skillmap)
else run=(uvx --quiet --from git+https://github.com/albertnahas/skillmap skillmap); fi

out=$(cd "$root" && "${run[@]}" check . --changed --format text 2>&1)
case $? in
  0) exit 0 ;;
  1) { echo "$out"; echo; echo "skillmap: your changes broke these references. Fix them" \
       "(\`skillmap fix . --write\` applies the ones with a single clear target), then continue."; } >&2
     exit 2 ;;
  *) exit 0 ;;  # skillmap itself failed: never block the session on a tool problem
esac
