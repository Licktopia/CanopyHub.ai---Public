#!/usr/bin/env bash
# Prevent Git Bash on Windows from converting Unix paths (e.g. /health) to
# Windows paths (e.g. C:/Program Files/Git/health) in AWS CLI arguments.
export MSYS_NO_PATHCONV=1
# =============================================================================
# set_secret.sh -- Wire a Secrets Manager secret into an ECS task definition
# =============================================================================
# Fetches the current task definition, patches the secrets array with a new
# NAME=secret-id pair, registers a new revision, and redeploys the service.
#
# Usage:
#   ./scripts/aws/set_secret.sh <service> NAME=secret-id [NAME=secret-id ...] [--wait]
#
# Services:
#   query      -- sip-query-service
#   ingestion  -- sip-ingestion-service
#   worker     -- sip-worker-service
#   both       -- update query + worker
#   all        -- update all three services
#
# Flags:
#   --wait  Block until the new tasks are running and healthy.
#
# Examples:
#   ./scripts/aws/set_secret.sh query DEEPGRAM_API_KEY=sip/deepgram-api-key
#   ./scripts/aws/set_secret.sh both SOME_SECRET=sip/some-secret --wait
#
# Notes:
#   - The secret-id is resolved to an ARN via Secrets Manager automatically.
#   - Adds the entry if it does not exist; overwrites it if it does.
#   - For plain env vars (non-sensitive), use set_env.sh instead.
#   - Requires: aws CLI, python3 (or python on Windows)
#   - AWS profile / region must already be configured (us-east-1, sip-admin).
# =============================================================================

set -euo pipefail

REGION="us-east-1"
CLUSTER="sip-cluster"

# ── Helpers ───────────────────────────────────────────────────────────────────

usage() {
  echo "Usage: $0 <query|ingestion|worker|both|all> NAME=secret-id [NAME=secret-id ...] [--wait]"
  exit 1
}

require_cmd() {
  command -v "$1" &>/dev/null || { echo "Error: '$1' is required but not installed."; exit 1; }
}

# Resolve a Secrets Manager secret-id (name or ARN) to its full ARN.
resolve_arn() {
  local secret_id="$1"
  aws secretsmanager describe-secret \
    --secret-id "$secret_id" \
    --query "ARN" --output text --region "$REGION"
}

# Upsert NAME=ARN pairs into a task definition's secrets array using Python.
# Prints the full updated task-definition JSON to stdout.
patch_secrets() {
  local td_json="$1"
  local container="$2"
  shift 2
  # remaining args are NAME=ARN pairs

  $PYTHON - "$td_json" "$container" "$@" <<'PYEOF'
import json, sys

td   = json.loads(sys.argv[1])
name = sys.argv[2]
pairs = {}
for p in sys.argv[3:]:
    k, v = p.split("=", 1)
    pairs[k] = v

for c in td["containerDefinitions"]:
    if c["name"] == name:
        secrets = {s["name"]: s["valueFrom"] for s in c.get("secrets", [])}
        secrets.update(pairs)
        c["secrets"] = [{"name": k, "valueFrom": v} for k, v in secrets.items()]

print(json.dumps(td))
PYEOF
}

# Update one ECS service: register a new task def revision with patched secrets,
# then force a rolling redeployment.
update_service() {
  local family="$1"
  local service="$2"
  local container="$3"
  shift 3
  local pairs=("$@")

  echo ""
  echo "── $family ──────────────────────────────────────────────"

  # 1. Fetch current task definition
  echo "  Fetching current task definition..."
  local td
  td=$(aws ecs describe-task-definition --task-definition "$family" \
    --query 'taskDefinition' --output json)

  # 2. Resolve each secret-id to its ARN
  local resolved_pairs=()
  for pair in "${pairs[@]}"; do
    local env_name="${pair%%=*}"
    local secret_id="${pair#*=}"
    echo "  Resolving secret: $secret_id"
    local arn
    arn=$(resolve_arn "$secret_id")
    echo "  Wiring $env_name → $arn"
    resolved_pairs+=("${env_name}=${arn}")
  done

  # 3. Patch the secrets array
  local patched
  patched=$(patch_secrets "$td" "$container" "${resolved_pairs[@]}")

  # 4. Extract only the fields accepted by register-task-definition
  local new_td
  new_td=$($PYTHON - "$patched" <<'PYEOF'
import json, sys
td = json.loads(sys.argv[1])
keep = ["family","taskRoleArn","executionRoleArn","networkMode","cpu","memory",
        "containerDefinitions","volumes","requiresCompatibilities"]
out = {k: td[k] for k in keep if k in td}
print(json.dumps(out))
PYEOF
)

  # 5. Register new revision
  echo "  Registering new task definition revision..."
  local new_arn
  new_arn=$(aws ecs register-task-definition \
    --cli-input-json "$new_td" \
    --query 'taskDefinition.taskDefinitionArn' --output text)
  echo "  Registered: $new_arn"

  # 6. Update service
  echo "  Deploying to $service..."
  local svc_name
  svc_name=$(aws ecs update-service \
    --cluster "$CLUSTER" \
    --service "$service" \
    --task-definition "$new_arn" \
    --force-new-deployment \
    --output text \
    --query 'service.serviceName')
  echo "  Service $svc_name updated -- rolling restart in progress"
}

# ── Parse flags ───────────────────────────────────────────────────────────────

WAIT=false
POSITIONAL=()
for arg in "$@"; do
  [[ "$arg" == "--wait" ]] && WAIT=true || POSITIONAL+=("$arg")
done
set -- "${POSITIONAL[@]+"${POSITIONAL[@]}"}"

# ── Validate ──────────────────────────────────────────────────────────────────

require_cmd aws

PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)
[[ -n "$PYTHON" ]] || { echo "Error: 'python3' or 'python' is required but not installed."; exit 1; }

[[ $# -lt 2 ]] && usage

TARGET="$1"; shift
PAIRS=("$@")

for pair in "${PAIRS[@]}"; do
  [[ "$pair" == *=* ]] || { echo "Error: '$pair' is not in NAME=secret-id format."; exit 1; }
done

# ── Dispatch ──────────────────────────────────────────────────────────────────

case "$TARGET" in
  query)
    update_service "sip-query"     "sip-query-service"     "query"     "${PAIRS[@]}"
    ;;
  ingestion)
    update_service "sip-ingestion" "sip-ingestion-service" "ingestion" "${PAIRS[@]}"
    ;;
  worker)
    update_service "sip-worker"    "sip-worker-service"    "worker"    "${PAIRS[@]}"
    ;;
  both)
    update_service "sip-query"     "sip-query-service"     "query"     "${PAIRS[@]}"
    update_service "sip-worker"    "sip-worker-service"    "worker"    "${PAIRS[@]}"
    ;;
  all)
    update_service "sip-query"     "sip-query-service"     "query"     "${PAIRS[@]}"
    update_service "sip-ingestion" "sip-ingestion-service" "ingestion" "${PAIRS[@]}"
    update_service "sip-worker"    "sip-worker-service"    "worker"    "${PAIRS[@]}"
    ;;
  *)
    echo "Error: unknown service '$TARGET'. Use query, ingestion, worker, both, or all."
    usage
    ;;
esac

# ── Optional wait ─────────────────────────────────────────────────────────────

if $WAIT; then
  echo ""
  echo "Waiting for services to stabilize (this can take ~2 min)..."
  case "$TARGET" in
    query)     aws ecs wait services-stable --cluster "$CLUSTER" --services "sip-query-service" ;;
    ingestion) aws ecs wait services-stable --cluster "$CLUSTER" --services "sip-ingestion-service" ;;
    worker)    aws ecs wait services-stable --cluster "$CLUSTER" --services "sip-worker-service" ;;
    both)      aws ecs wait services-stable --cluster "$CLUSTER" \
                 --services "sip-query-service" "sip-worker-service" ;;
    all)       aws ecs wait services-stable --cluster "$CLUSTER" \
                 --services "sip-query-service" "sip-ingestion-service" "sip-worker-service" ;;
  esac
  echo "Deployment complete."
fi
