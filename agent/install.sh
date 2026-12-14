#!/bin/sh
# Install the agent setup into the repo's .claude/ directory. Idempotent.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
repo=$(dirname "$here")
dest="$repo/.claude"

mkdir -p "$dest/commands" "$dest/hooks"

cp "$here/settings.json" "$dest/settings.json"
echo "installed $dest/settings.json"

for f in "$here"/commands/*.md; do
  cp "$f" "$dest/commands/"
  echo "installed $dest/commands/$(basename "$f")"
done

for f in "$here"/hooks/*.sh; do
  cp "$f" "$dest/hooks/"
  chmod +x "$dest/hooks/$(basename "$f")"
  echo "installed $dest/hooks/$(basename "$f")"
done

if [ -e "$repo/CLAUDE.md" ]; then
  echo "kept existing $repo/CLAUDE.md (not overwritten)"
else
  cp "$here/CLAUDE.md" "$repo/CLAUDE.md"
  echo "installed $repo/CLAUDE.md"
fi
echo "done"
