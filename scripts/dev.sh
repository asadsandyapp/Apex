#!/usr/bin/env bash
# Boot backend + frontend in dev mode. Ctrl-C stops both.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

cleanup() {
  echo "Shutting down…"
  jobs -p | xargs -r kill 2>/dev/null || true
}
trap cleanup EXIT INT TERM

(
  cd backend
  ./run.sh
) &
BACK_PID=$!

(
  cd frontend
  if [ ! -d node_modules ]; then npm install; fi
  npm run dev
) &
FRONT_PID=$!

wait $BACK_PID $FRONT_PID
