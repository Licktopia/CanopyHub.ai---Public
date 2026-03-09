#!/usr/bin/env bash
# =============================================================================
# Phase 5C Session 1 — AWS Foundation Setup
# =============================================================================
# Automates Steps 3-5 of the AWS foundation plan:
#   Step 3: ECR repository
#   Step 4: IAM roles (execution, task, GitHub Actions OIDC)
#   Step 5: Secrets Manager entries (placeholders — you supply the values)
#
# Prerequisites:
#   - AWS CLI installed and configured (aws configure) as the sip-admin user
#   - Run: aws sts get-caller-identity   → confirm you are sip-admin in us-east-1
#   - Docker installed and running (for the test push in Step 3)
#
# Usage:
#   chmod +x scripts/aws/setup_foundation.sh
#   ./scripts/aws/setup_foundation.sh
#
# The script is idempotent: re-running it is safe. AWS returns
# "AlreadyExistsException" / "EntityAlreadyExists" for resources that already
# exist; the script treats those as success (set -e is NOT used globally —
# individual commands are checked instead).
# =============================================================================

set -uo pipefail

REGION="us-east-1"
REPO_NAME_QUERY="sip-analyzer"      # query API image
REPO_NAME_INGESTION="sip-ingestion" # ingestion HTTP API image
REPO_NAME_WORKER="sip-worker"       # Celery worker image
GITHUB_ORG="Licktopia"
GITHUB_REPO="Legal-Document-Analyzer"

# ── Colour helpers ─────────────────────────────────────────────────────────────
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'  # No Colour

info()    { echo -e "${GREEN}[INFO]${NC}  $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*" >&2; }
section() { echo -e "\n${GREEN}━━━ $* ━━━${NC}"; }

# ── Resolve account ID ─────────────────────────────────────────────────────────
section "Resolving AWS account identity"
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text 2>/dev/null)
if [[ -z "$ACCOUNT_ID" ]]; then
  error "Could not retrieve account ID. Run 'aws configure' first."
  exit 1
fi
CALLER=$(aws sts get-caller-identity --query Arn --output text)
info "Account ID : $ACCOUNT_ID"
info "Caller ARN : $CALLER"
info "Region     : $REGION"
ECR_REGISTRY="${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com"


# =============================================================================
# Step 3 — ECR Repositories (query + ingestion)
# =============================================================================
section "Step 3 — ECR Repositories"

create_ecr_repo() {
  local name="$1"
  if aws ecr describe-repositories --repository-names "$name" --region "$REGION" \
       --query "repositories[0].repositoryArn" --output text &>/dev/null; then
    warn "Repository '$name' already exists — skipping creation"
  else
    aws ecr create-repository \
      --repository-name "$name" \
      --region "$REGION" \
      --image-scanning-configuration scanOnPush=true \
      > /dev/null
    info "Created ECR repository: ${ECR_REGISTRY}/${name}"
  fi
  info "Repository URI: ${ECR_REGISTRY}/${name}"
}

create_ecr_repo "$REPO_NAME_QUERY"
create_ecr_repo "$REPO_NAME_INGESTION"
create_ecr_repo "$REPO_NAME_WORKER"


# =============================================================================
# Step 4a — ECS Task Execution Role
# =============================================================================
# Used by the ECS control plane (not the app):
#   - Pull container images from ECR
#   - Write container logs to CloudWatch
#   - Read secrets from Secrets Manager and inject them as env vars
# =============================================================================
section "Step 4a — ECS Task Execution Role"

EXECUTION_ROLE="sip-ecs-execution-role"

TRUST_ECS='{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Service": "ecs-tasks.amazonaws.com"},
    "Action": "sts:AssumeRole"
  }]
}'

if aws iam get-role --role-name "$EXECUTION_ROLE" &>/dev/null; then
  warn "Role '$EXECUTION_ROLE' already exists — skipping creation"
else
  aws iam create-role \
    --role-name "$EXECUTION_ROLE" \
    --assume-role-policy-document "$TRUST_ECS" \
    > /dev/null
  info "Created role: $EXECUTION_ROLE"
fi

# Attach AWS-managed policy for ECR pull + CloudWatch logs
aws iam attach-role-policy \
  --role-name "$EXECUTION_ROLE" \
  --policy-arn arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy \
  2>/dev/null && info "Attached AmazonECSTaskExecutionRolePolicy" \
  || warn "AmazonECSTaskExecutionRolePolicy already attached — skipping"

# Inline policy: read secrets named sip/* from Secrets Manager
# ECS injects these as container env vars via the `secrets` block in task definitions.
aws iam put-role-policy \
  --role-name "$EXECUTION_ROLE" \
  --policy-name SecretsManagerRead \
  --policy-document '{
    "Version": "2012-10-17",
    "Statement": [{
      "Effect": "Allow",
      "Action": ["secretsmanager:GetSecretValue"],
      "Resource": "arn:aws:secretsmanager:us-east-1:*:secret:sip/*"
    }]
  }'
info "Put inline policy SecretsManagerRead on $EXECUTION_ROLE"


# =============================================================================
# Step 4b — ECS Task Role
# =============================================================================
# Used by the running application code.
# Minimal now — S3 policy and other app-level permissions are added in Session 2
# when the S3 bucket is provisioned.
# =============================================================================
section "Step 4b — ECS Task Role"

TASK_ROLE="sip-ecs-task-role"

if aws iam get-role --role-name "$TASK_ROLE" &>/dev/null; then
  warn "Role '$TASK_ROLE' already exists — skipping creation"
else
  aws iam create-role \
    --role-name "$TASK_ROLE" \
    --assume-role-policy-document "$TRUST_ECS" \
    > /dev/null
  info "Created role: $TASK_ROLE"
fi


# =============================================================================
# Step 4c — GitHub Actions OIDC Role
# =============================================================================
# Allows GitHub Actions workflows to assume this role via OIDC — no long-lived
# access keys stored as GitHub secrets.
#
# Scope: only workflows from the configured org/repo can assume this role,
# and only from the 'repo:ORG/REPO:*' subject (any branch/tag/PR).
# =============================================================================
section "Step 4c — GitHub Actions OIDC Role"

GH_ROLE="sip-github-actions-role"
OIDC_URL="https://token.actions.githubusercontent.com"
OIDC_PROVIDER_ARN="arn:aws:iam::${ACCOUNT_ID}:oidc-provider/token.actions.githubusercontent.com"
# GitHub's OIDC thumbprint for token.actions.githubusercontent.com
GH_THUMBPRINT="6938fd4d98bab03faadb97b34396831e3780aea1"

# Create OIDC provider if it doesn't exist
if aws iam list-open-id-connect-providers \
     --query "OpenIDConnectProviderList[?ends_with(Arn, 'token.actions.githubusercontent.com')]" \
     --output text | grep -q token.actions; then
  warn "GitHub OIDC provider already exists — skipping"
else
  aws iam create-open-id-connect-provider \
    --url "$OIDC_URL" \
    --client-id-list sts.amazonaws.com \
    --thumbprint-list "$GH_THUMBPRINT" \
    > /dev/null
  info "Created OIDC provider for GitHub Actions"
fi

GH_TRUST=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {
      "Federated": "${OIDC_PROVIDER_ARN}"
    },
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com"
      },
      "StringLike": {
        "token.actions.githubusercontent.com:sub": "repo:${GITHUB_ORG}/${GITHUB_REPO}:*"
      }
    }
  }]
}
EOF
)

if aws iam get-role --role-name "$GH_ROLE" &>/dev/null; then
  warn "Role '$GH_ROLE' already exists — skipping creation"
else
  aws iam create-role \
    --role-name "$GH_ROLE" \
    --assume-role-policy-document "$GH_TRUST" \
    > /dev/null
  info "Created role: $GH_ROLE"
fi

# Inline policy: ECR push + ECS deploy permissions
# ECR GetAuthorizationToken applies to all resources (no ARN filter possible).
# ECS and IAM PassRole scoped to * for now — can be tightened once cluster ARNs are known.
aws iam put-role-policy \
  --role-name "$GH_ROLE" \
  --policy-name ECRAndECSDeploy \
  --policy-document '{
    "Version": "2012-10-17",
    "Statement": [
      {
        "Sid": "ECRPush",
        "Effect": "Allow",
        "Action": [
          "ecr:GetAuthorizationToken",
          "ecr:BatchCheckLayerAvailability",
          "ecr:GetDownloadUrlForLayer",
          "ecr:BatchGetImage",
          "ecr:InitiateLayerUpload",
          "ecr:UploadLayerPart",
          "ecr:CompleteLayerUpload",
          "ecr:PutImage"
        ],
        "Resource": "*"
      },
      {
        "Sid": "ECSDeploy",
        "Effect": "Allow",
        "Action": [
          "ecs:DescribeServices",
          "ecs:UpdateService",
          "ecs:RegisterTaskDefinition",
          "ecs:DescribeTaskDefinition"
        ],
        "Resource": "*"
      },
      {
        "Sid": "PassExecutionAndTaskRoles",
        "Effect": "Allow",
        "Action": ["iam:PassRole"],
        "Resource": [
          "arn:aws:iam::*:role/sip-ecs-execution-role",
          "arn:aws:iam::*:role/sip-ecs-task-role"
        ]
      }
    ]
  }'
info "Put inline policy ECRAndECSDeploy on $GH_ROLE"


# =============================================================================
# Step 5 — Secrets Manager
# =============================================================================
# Creates placeholder secrets. The script will prompt you for actual values.
# ECS task definitions reference these via `valueFrom` in the `secrets` block.
# =============================================================================
section "Step 5 — Secrets Manager"

create_secret() {
  local name="$1"
  local prompt_label="$2"

  if aws secretsmanager describe-secret --secret-id "$name" --region "$REGION" &>/dev/null; then
    warn "Secret '$name' already exists — skipping (use AWS console or CLI to rotate the value)"
    return 0
  fi

  echo -n "Enter value for $prompt_label (input hidden): "
  read -rs SECRET_VALUE
  echo  # newline after hidden input

  if [[ -z "$SECRET_VALUE" ]]; then
    warn "Empty value — creating placeholder secret '$name'. Update it before deploying."
    SECRET_VALUE="PLACEHOLDER_REPLACE_ME"
  fi

  aws secretsmanager create-secret \
    --name "$name" \
    --secret-string "$SECRET_VALUE" \
    --region "$REGION" \
    > /dev/null
  info "Created secret: $name"
}

create_secret "sip/anthropic-api-key" "Anthropic API key (sk-ant-...)"
create_secret "sip/voyage-api-key"    "Voyage AI API key (pa-...)"


# =============================================================================
# Verification
# =============================================================================
section "Verification"

echo ""
info "Account identity:"
aws sts get-caller-identity

echo ""
info "ECR repositories:"
for repo in "$REPO_NAME_QUERY" "$REPO_NAME_INGESTION"; do
  aws ecr describe-repositories --repository-names "$repo" \
    --query "repositories[0].{URI:repositoryUri,Scanning:imageScanningConfiguration.scanOnPush}" \
    --output table
done

echo ""
info "Images in ECR (expect empty at this stage):"
for repo in "$REPO_NAME_QUERY" "$REPO_NAME_INGESTION"; do
  echo "  $repo:"
  aws ecr list-images --repository-name "$repo" \
    --query "imageIds[*].imageTag" --output table 2>/dev/null || echo "  (none yet)"
done

echo ""
info "IAM roles:"
for role in "$EXECUTION_ROLE" "$TASK_ROLE" "$GH_ROLE"; do
  aws iam get-role --role-name "$role" \
    --query "Role.{Name:RoleName,ARN:Arn}" --output table
done

echo ""
info "Secrets:"
aws secretsmanager list-secrets \
  --filters Key=name,Values=sip/ \
  --query "SecretList[*].{Name:Name,ARN:ARN}" \
  --output table 2>/dev/null || \
aws secretsmanager list-secrets \
  --query "SecretList[?starts_with(Name,'sip/')].{Name:Name,ARN:ARN}" \
  --output table


# =============================================================================
# Next steps printed after successful run
# =============================================================================
section "Done — next steps"

cat <<NEXT

1. Add these three secrets to your GitHub repo:
   Settings → Secrets and variables → Actions → New repository secret

     AWS_ROLE_ARN  = arn:aws:iam::${ACCOUNT_ID}:role/${GH_ROLE}
     AWS_REGION    = ${REGION}
     ECR_REGISTRY  = ${ECR_REGISTRY}

2. Test the Docker push pipeline (optional — confirms ECR auth works):

     aws ecr get-login-password --region ${REGION} | docker login --username AWS --password-stdin ${ECR_REGISTRY}

     docker build --platform linux/amd64 -f Dockerfile.query -t sip-analyzer .
     docker push ${ECR_REGISTRY}/${REPO_NAME_QUERY}:latest

     docker build --platform linux/amd64 -f Dockerfile.ingestion -t sip-ingestion .
     docker push ${ECR_REGISTRY}/${REPO_NAME_INGESTION}:latest

3. When ready, run Session 2 scripts to provision:
     - ECS cluster + Fargate services
     - ElastiCache Redis
     - RDS Postgres + pgvector
     - S3 bucket for document storage

NEXT
