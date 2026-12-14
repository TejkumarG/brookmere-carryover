#!/bin/sh
# PostToolUse hook: run unit tests when a file under carryover/ or tests/ was edited.
# Reads hook JSON on stdin. Exit 0 on pass or skip; exit 2 with stderr on failure.

input=$(cat)
file=$(printf '%s' "$input" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    print((d.get("tool_input") or {}).get("file_path") or "")
except Exception:
    print("")
' 2>/dev/null)

[ -n "$file" ] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
case "$file" in
  "$root"/carryover/*|"$root"/tests/*|carryover/*|tests/*) ;;
  *) exit 0 ;;
esac

cd "$root" || exit 0
out=$(python3 -m unittest discover -s tests 2>&1)
status=$?
if [ "$status" -ne 0 ]; then
  {
    echo "Unit tests failed after editing $file. Fix before continuing."
    printf '%s\n' "$out" | tail -n 40
  } >&2
  exit 2
fi
exit 0
