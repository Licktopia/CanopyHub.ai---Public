#!/usr/bin/env bash
# dev.sh — Start all SIP Document Analyzer services locally
#
# Starts:
#   - Query API        (port 8000)  → logs/query-api.log
#   - Ingestion API    (port 8001)  → logs/ingestion-api.log
#   - Celery worker                 → logs/worker.log
#   - Query frontend   (port 5173)  → logs/query-frontend.log
#   - Ingestion frontend (port 5174) → logs/ingestion-frontend.log
#
# PIDs are saved to .dev-pids so stop-dev.sh can kill them cleanly.

set -e

ROOT="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$ROOT/logs/dev"
PID_FILE="$ROOT/.dev-pids"

mkdir -p "$LOG_DIR"

# Bail if already running
if [ -f "$PID_FILE" ]; then
  echo "Dev services may already be running (.dev-pids exists)."
  echo "Run ./stop-dev.sh first, or delete .dev-pids if stale."
  exit 1
fi

echo "Starting SIP Document Analyzer dev services..."
echo ""

start_service() {
  local name="$1"
  local log="$LOG_DIR/$2"
  shift 2
  # Run from ROOT so relative imports resolve correctly
  "$@" >> "$log" 2>&1 &
  local pid=$!
  echo "$pid" >> "$PID_FILE"
  printf "  %-24s PID %-6s  → %s\n" "$name" "$pid" "logs/dev/$( basename "$log" )"
}

# ── Python backends ────────────────────────────────────────────────────────
start_service "Query API (8000)"      "query-api.log" \
  uv run uvicorn query.main:app --reload --port 8000

start_service "Ingestion API (8001)"  "ingestion-api.log" \
  uv run uvicorn ingestion.main:app --reload --port 8001

start_service "Celery worker"         "worker.log" \
  uv run celery -A ingestion.celery_app worker --loglevel=info

# ── React frontends ────────────────────────────────────────────────────────
# npm run dev is run from each frontend directory
start_service "Query frontend (5173)" "query-frontend.log" \
  bash -c "cd '$ROOT/query/frontend' && npm run dev"

start_service "Ingestion frontend (5174)" "ingestion-frontend.log" \
  bash -c "cd '$ROOT/ingestion/frontend' && npm run dev"

echo ""
echo "All services started. URLs:"
echo "  Query frontend   → http://localhost:5173"
echo "  Ingestion frontend → http://localhost:5174"
echo "  Query API        → http://localhost:8000"
echo "  Ingestion API    → http://localhost:8001"
echo ""
echo "Logs: $LOG_DIR/"
echo "Stop: ./stop-dev.sh"
