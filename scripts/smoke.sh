#!/usr/bin/env bash
# Run the built frontend against a fresh local API process.
set -euo pipefail
cd "$(dirname "$0")/.."
log="$(mktemp -d)"
"${API_PYTHON:-python}" -m uvicorn api.main:app --host 127.0.0.1 --port 8000 >"$log/api" 2>&1 &
api=$!
(cd frontend && exec ./node_modules/.bin/vite preview --host 127.0.0.1 --port 5173 --strictPort) >"$log/ui" 2>&1 &
ui=$!
cleanup() {
    result=$?
    kill "$api" "$ui" 2>/dev/null || true
    wait "$api" "$ui" 2>/dev/null || true
    if ((result != 0)); then cat "$log/api" "$log/ui"; fi
    rm -rf "$log"
}
trap cleanup EXIT
for attempt in {1..100}; do
    kill -0 "$api" "$ui"
    if curl -sf http://127.0.0.1:5173/api/health >/dev/null; then
        python scripts/walkthrough.py "$@"
        exit 0
    fi
    sleep 0.25
done
echo "The local services did not start." >&2
exit 1
