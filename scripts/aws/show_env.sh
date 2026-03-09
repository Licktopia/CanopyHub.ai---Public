#!/usr/bin/env bash
# =============================================================================
# show_env.sh -- Display environment variables set on deployed ECS services
# =============================================================================
# Usage:
#   ./scripts/aws/show_env.sh [service]
#
# Services:
#   query      -- sip-query
#   ingestion  -- sip-ingestion
#   worker     -- sip-worker
#   (omit)     -- show all three
#
# Example:
#   ./scripts/aws/show_env.sh
#   ./scripts/aws/show_env.sh query
# =============================================================================

set -euo pipefail
export MSYS_NO_PATHCONV=1

show_service() {
  local family="$1"
  echo ""
  echo "── $family ──────────────────────────────────────────────"
  aws ecs describe-task-definition --task-definition "$family" \
    --query "taskDefinition.containerDefinitions[0].environment[*].{name:name,value:value}" \
    --output table
}

TARGET="${1:-all}"

case "$TARGET" in
  query)     show_service "sip-query" ;;
  ingestion) show_service "sip-ingestion" ;;
  worker)    show_service "sip-worker" ;;
  all|*)
    show_service "sip-query"
    show_service "sip-ingestion"
    show_service "sip-worker"
    ;;
esac
