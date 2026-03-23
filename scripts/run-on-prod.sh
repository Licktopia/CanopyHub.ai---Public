#!/usr/bin/env bash
# =============================================================================
# run-on-prod.sh — Run a Python script inside a one-off prod Fargate task
# =============================================================================
# Usage:
#   ./scripts/run-on-prod.sh [--service query|ingestion] [--cpu N] [--memory N] <script_path> [script_args...]
#
# --service  Which ECS service image to use (default: query).
#            Use "ingestion" for scripts that import ingestion modules
#            (e.g. ingestion/scripts/extract_toc.py, extract_entities.py).
# --cpu      Fargate CPU units (default: 1024 = 1 vCPU).
# --memory   Fargate memory in MiB (default: 4096 = 4 GB).
#            Valid Fargate combos: 256/512-2048, 512/1024-4096, 1024/2048-8192.
#
# Examples:
#   ./scripts/run-on-prod.sh scripts/generate_summaries.py [--dry-run] [--force]
#   ./scripts/run-on-prod.sh --service ingestion ingestion/scripts/extract_toc.py [--force]
#   ./scripts/run-on-prod.sh --service ingestion ingestion/scripts/extract_entities.py
#
# The script must already exist inside the chosen Docker image.
# All extra arguments after the script path are forwarded to the script.
#
# The task uses the same task definition, network config, and secrets as the
# live service, so it has full access to RDS, Secrets Manager, etc.
#
# Exit code mirrors the container's exit code (0 = success).
# =============================================================================

set -euo pipefail

# Prevent Git Bash (MSYS2) from converting /ecs/... paths to Windows paths
export MSYS_NO_PATHCONV=1

CLUSTER="sip-cluster"
SUBNET="subnet-00601f81145fb9f9d"   # any private subnet in the VPC
SG="sg-0f623200d7be0a99e"
REGION="us-east-1"
POLL_INTERVAL=10

# ---------------------------------------------------------------------------
# Args
# ---------------------------------------------------------------------------
SERVICE="query"   # default
CPU="1024"        # 1 vCPU — double the service default for one-off scripts
MEMORY="4096"     # 4 GB — enough for pdfplumber on large PDFs
PYTHON=$(command -v python3 2>/dev/null || command -v python)

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 [--service query|ingestion] [--cpu N] [--memory N] <script_path> [script_args...]" >&2
  exit 1
fi

while [[ "${1:-}" == --* ]]; do
  case "$1" in
    --service)  SERVICE="$2"; shift 2 ;;
    --cpu)      CPU="$2";     shift 2 ;;
    --memory)   MEMORY="$2";  shift 2 ;;
    *) break ;;
  esac
done

if [[ "$SERVICE" != "query" && "$SERVICE" != "ingestion" ]]; then
  echo "Error: --service must be 'query' or 'ingestion'" >&2
  exit 1
fi

# Resolve service-specific ECS config
if [[ "$SERVICE" == "ingestion" ]]; then
  TASK_DEF="sip-ingestion"
  CONTAINER="ingestion"
  LOG_GROUP="/ecs/sip-ingestion"
else
  TASK_DEF="sip-query"
  CONTAINER="query"
  LOG_GROUP="/ecs/sip-query"
fi

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 [--service query|ingestion] <script_path> [script_args...]" >&2
  exit 1
fi

SCRIPT_PATH="$1"
shift
SCRIPT_ARGS=("$@")

# Build the command array JSON for --overrides
CMD_JSON=$("$PYTHON" -c "
import json, sys
cmd = ['python', sys.argv[1]] + sys.argv[2:]
print(json.dumps(cmd))
" "$SCRIPT_PATH" "${SCRIPT_ARGS[@]+"${SCRIPT_ARGS[@]}"}")

OVERRIDES=$("$PYTHON" -c "
import json, sys
cmd = json.loads(sys.argv[1])
overrides = {'containerOverrides': [{'name': '$CONTAINER', 'command': cmd}]}
# Bump CPU/memory for one-off tasks: pdfplumber and large PDFs need headroom.
overrides['cpu'] = '$CPU'
overrides['memory'] = '$MEMORY'
print(json.dumps(overrides))
" "$CMD_JSON")

echo "==> Launching one-off Fargate task"
echo "    Script : $SCRIPT_PATH ${SCRIPT_ARGS[*]+"${SCRIPT_ARGS[*]}"}"
echo "    Cluster: $CLUSTER  Task def: $TASK_DEF  CPU: $CPU  Memory: $MEMORY"
echo ""

TASK_ARN=$(aws ecs run-task \
  --cluster "$CLUSTER" \
  --task-definition "$TASK_DEF" \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNET],securityGroups=[$SG],assignPublicIp=ENABLED}" \
  --overrides "$OVERRIDES" \
  --region "$REGION" \
  --query 'tasks[0].taskArn' \
  --output text)

TASK_ID="${TASK_ARN##*/}"
echo "    Task ID: $TASK_ID"
echo ""

# ---------------------------------------------------------------------------
# Poll until stopped
# ---------------------------------------------------------------------------
echo "==> Waiting for task to complete..."
while true; do
  TASK_STATUS=$(aws ecs describe-tasks \
    --cluster "$CLUSTER" \
    --tasks "$TASK_ARN" \
    --region "$REGION" \
    --query 'tasks[0].lastStatus' \
    --output text)
  echo "    Status: $TASK_STATUS"
  if [[ "$TASK_STATUS" == "STOPPED" ]]; then break; fi
  sleep "$POLL_INTERVAL"
done

# ---------------------------------------------------------------------------
# Print logs
# ---------------------------------------------------------------------------
echo ""
echo "==> CloudWatch logs:"
LOG_STREAM="ecs/$CONTAINER/$TASK_ID"
aws logs get-log-events \
  --log-group-name "$LOG_GROUP" \
  --log-stream-name "$LOG_STREAM" \
  --region "$REGION" \
  --query 'events[*].message' \
  --output text 2>/dev/null | sed 's/\t/\n/g' || echo "    (no logs found at $LOG_GROUP/$LOG_STREAM)"

# ---------------------------------------------------------------------------
# Exit with container's exit code
# ---------------------------------------------------------------------------
EXIT_CODE=$(aws ecs describe-tasks \
  --cluster "$CLUSTER" \
  --tasks "$TASK_ARN" \
  --region "$REGION" \
  --query 'tasks[0].containers[0].exitCode' \
  --output text)

echo ""
if [[ "$EXIT_CODE" == "0" ]]; then
  echo "==> Done (exit code 0)"
else
  echo "==> Task failed (exit code $EXIT_CODE)" >&2
fi

exit "$EXIT_CODE"