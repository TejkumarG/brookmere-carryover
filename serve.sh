#!/bin/sh
# Optional HTTP API (FastAPI). The command line (./run.sh) does not need it.
#   pip install -r requirements-api.txt   (once)
#   ./serve.sh                            -> http://127.0.0.1:8000/docs
set -eu
cd "$(dirname "$0")"
exec python3 -m uvicorn carryover.api:app --host 127.0.0.1 --port "${PORT:-8000}"
