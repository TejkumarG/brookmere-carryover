#!/bin/sh
# One command: carry reviews through every claims version in a pack.
#   ./run.sh                      -> uses data/pack_v2, writes out/
#   ./run.sh <pack_dir> [out_dir] [extra args, e.g. --prior-carry file]
set -eu
cd "$(dirname "$0")"
PACK="${1:-data/pack_v2}"
OUT="${2:-out}"
[ $# -gt 0 ] && shift
[ $# -gt 0 ] && shift
exec python3 -m carryover run --pack "$PACK" --out "$OUT" "$@"
