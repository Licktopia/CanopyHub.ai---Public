#!/usr/bin/env bash
# stop-dev.sh — Stop all SIP Document Analyzer dev services

ROOT="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$ROOT/.dev-pids"

if [ ! -f "$PID_FILE" ]; then
  echo "No .dev-pids file found — nothing to stop."
  exit 0
fi

echo "Stopping SIP Document Analyzer dev services..."

while IFS= read -r pid; do
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null && echo "  Killed PID $pid" || echo "  Failed to kill PID $pid"
  else
    echo "  PID $pid already gone"
  fi
done < "$PID_FILE"

rm -f "$PID_FILE"
echo "Done."
