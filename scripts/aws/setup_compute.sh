#!/usr/bin/env bash
# Prevent Git Bash on Windows from converting Unix paths (e.g. /health) to
# Windows paths (e.g. C:/Program Files/Git/health) in AWS CLI arguments.
export MSYS_NO_PATHCONV=1
# =============================================================================
# Phase 5C Session 2 — Compute Layer
# =============================================================================
# Provisions everything needed to run the two ECS services in production:
#
#   Step 1  — Security groups (ALB, query, worker, RDS, EFS, Redis)
#   Step 2  — EFS filesystem + access point (uploaded PDFs only)
#   Step 3  — ElastiCache Redis (Celery broker + result backend)
#   Step 4  — RDS PostgreSQL + pgvector (replaces ChromaDB)
#   Step 5  — CloudWatch log groups (structured container logs)
#   Step 6  — Application Load Balancer (stable URL for the query service)
#   Step 7  — ECS cluster (sip-cluster, Fargate)
#   Step 8  — ECS task definitions (query, worker)
#   Step 9  — ECS services (started with desired_count=1)
#
# Prerequisites:
#   - setup_foundation.sh has been run (ECR repos, IAM roles, Secrets Manager)
#   - Both Docker images have been pushed to ECR at least once
#   - AWS CLI configured as sip-admin in us-east-1
#
# Usage:
#   chmod +x scripts/aws/setup_compute.sh
#   ./scripts/aws/setup_compute.sh
#
# Idempotent: safe to re-run. Existing resources are detected and skipped.
# =============================================================================

set -uo pipefail

REGION="us-east-1"
CLUSTER_NAME="sip-cluster"

# ECS service and task definition names
SERVICE_QUERY="sip-query-service"
SERVICE_INGESTION="sip-ingestion-service"
SERVICE_WORKER="sip-worker-service"
TASK_DEF_QUERY="sip-query"
TASK_DEF_INGESTION="sip-ingestion"
TASK_DEF_WORKER="sip-worker"

# ElastiCache
REDIS_CLUSTER_ID="sip-redis"
REDIS_SUBNET_GROUP="sip-redis-subnet-group"

# EFS (documents only — no ChromaDB volume needed with pgvector)
EFS_NAME="sip-efs"

# RDS
RDS_INSTANCE_ID="sip-postgres"
RDS_DB_NAME="sip_analyzer"
RDS_USERNAME="sipapp"
RDS_SUBNET_GROUP="sip-rds-subnet-group"
RDS_SECRET_ID="sip/database-url"

# ALB
ALB_NAME="sip-alb"
TARGET_GROUP_NAME="sip-query-tg"
TARGET_GROUP_INGESTION_NAME="sip-ingestion-tg"

# CloudWatch log groups
LOG_GROUP_QUERY="/ecs/sip-query"
LOG_GROUP_INGESTION="/ecs/sip-ingestion"
LOG_GROUP_WORKER="/ecs/sip-worker"

# ── Colour helpers ─────────────────────────────────────────────────────────────
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

# All helpers write to stderr so they don't pollute $(...) subshell captures.
info()    { echo -e "${GREEN}[INFO]${NC}  $*" >&2; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*" >&2; }
error()   { echo -e "${RED}[ERROR]${NC} $*" >&2; }
section() { echo -e "\n${GREEN}--- $* ---${NC}" >&2; }

# ── Resolve account ID and default VPC ────────────────────────────────────────
section "Resolving AWS account identity and network"

ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
CALLER=$(aws sts get-caller-identity --query Arn --output text)
ECR_REGISTRY="${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com"
info "Account   : $ACCOUNT_ID"
info "Caller    : $CALLER"
info "Region    : $REGION"
info "ECR       : $ECR_REGISTRY"

# Use the default VPC — already exists with public subnets + internet gateway.
VPC_ID=$(aws ec2 describe-vpcs \
  --filters Name=isDefault,Values=true \
  --query "Vpcs[0].VpcId" \
  --output text --region "$REGION")
info "VPC       : $VPC_ID"

# Collect all subnet IDs in the default VPC. We need at least two subnets in
# different AZs for the ALB and ElastiCache.
SUBNET_IDS=$(aws ec2 describe-subnets \
  --filters Name=vpc-id,Values="$VPC_ID" \
  --query "Subnets[*].SubnetId" \
  --output text --region "$REGION")
SUBNET_ARRAY=($SUBNET_IDS)
info "Subnets   : ${SUBNET_ARRAY[*]}"


# =============================================================================
# Step 1 — Security Groups
# =============================================================================
# Five security groups with minimum required permissions:
#
#   sip-alb-sg    : Public-facing. Accepts HTTP on port 80 from the internet.
#   sip-query-sg  : Query service containers. Only the ALB can reach port 8000.
#   sip-worker-sg : Celery worker containers. No inbound — workers pull from Redis.
#   sip-rds-sg    : RDS PostgreSQL. Port 5432 open to query and worker SGs only.
#   sip-efs-sg    : EFS mount targets. NFS port 2049 from query and worker SGs.
# =============================================================================
section "Step 1 — Security Groups"

create_sg() {
  local name="$1"
  local desc="$2"
  local existing
  existing=$(aws ec2 describe-security-groups \
    --filters Name=group-name,Values="$name" Name=vpc-id,Values="$VPC_ID" \
    --query "SecurityGroups[0].GroupId" --output text --region "$REGION" 2>/dev/null)
  if [[ "$existing" != "None" && -n "$existing" ]]; then
    warn "Security group '$name' already exists: $existing"
    echo "$existing"
  else
    local sg_id
    sg_id=$(aws ec2 create-security-group \
      --group-name "$name" \
      --description "$desc" \
      --vpc-id "$VPC_ID" \
      --query "GroupId" --output text --region "$REGION")
    info "Created security group $name: $sg_id"
    echo "$sg_id"
  fi
}

SG_ALB=$(create_sg        "sip-alb-sg"        "SIP ALB inbound HTTP from internet")
SG_QUERY=$(create_sg      "sip-query-sg"      "SIP query service containers")
SG_INGESTION=$(create_sg  "sip-ingestion-sg"  "SIP ingestion HTTP service containers")
SG_WORKER=$(create_sg     "sip-worker-sg"     "SIP ingestion Celery worker containers")
SG_RDS=$(create_sg        "sip-rds-sg"        "SIP RDS PostgreSQL port 5432 from ECS tasks")
SG_EFS=$(create_sg        "sip-efs-sg"        "SIP EFS mount targets NFS from ECS tasks")

# Helper: add an inbound SG-to-SG rule only if it doesn't already exist
allow_ingress() {
  local sg_id="$1" proto="$2" port="$3" source="$4"
  aws ec2 authorize-security-group-ingress \
    --group-id "$sg_id" \
    --protocol "$proto" \
    --port "$port" \
    --source-group "$source" \
    --region "$REGION" 2>/dev/null \
    && info "  Allowed $proto:$port into $sg_id from $source" \
    || warn "  Rule $proto:$port → $sg_id from $source already exists"
}

allow_ingress_cidr() {
  local sg_id="$1" proto="$2" port="$3" cidr="$4"
  aws ec2 authorize-security-group-ingress \
    --group-id "$sg_id" \
    --protocol "$proto" \
    --port "$port" \
    --cidr "$cidr" \
    --region "$REGION" 2>/dev/null \
    && info "  Allowed $proto:$port into $sg_id from $cidr" \
    || warn "  Rule $proto:$port → $sg_id from $cidr already exists"
}

# ALB: accept HTTP from the internet
allow_ingress_cidr "$SG_ALB"    tcp 80   "0.0.0.0/0"

# Query service: only the ALB can connect on port 8000
allow_ingress      "$SG_QUERY"      tcp 8000 "$SG_ALB"

# Ingestion HTTP service: only the ALB can connect on port 8001
allow_ingress      "$SG_INGESTION"  tcp 8001 "$SG_ALB"

# RDS PostgreSQL: query, ingestion, and worker connect on port 5432
allow_ingress      "$SG_RDS"    tcp 5432 "$SG_QUERY"
allow_ingress      "$SG_RDS"    tcp 5432 "$SG_INGESTION"
allow_ingress      "$SG_RDS"    tcp 5432 "$SG_WORKER"

# EFS: NFS port 2049 — query, ingestion, and worker tasks mount the documents filesystem
allow_ingress      "$SG_EFS"    tcp 2049 "$SG_QUERY"
allow_ingress      "$SG_EFS"    tcp 2049 "$SG_INGESTION"
allow_ingress      "$SG_EFS"    tcp 2049 "$SG_WORKER"

info "Security groups configured"


# =============================================================================
# Step 2 — EFS Filesystem + Access Point
# =============================================================================
# EFS provides a shared, persistent network filesystem for uploaded PDF files.
# The query API saves uploads here; the Celery worker reads them for ingestion.
# Both tasks mount this at /app/data/documents.
#
# No ChromaDB volume is needed — vector storage is now in RDS (pgvector).
# =============================================================================
section "Step 2 — EFS Filesystem + Access Point"

EFS_ID=$(aws efs describe-file-systems \
  --query "FileSystems[?Tags[?Key=='Name' && Value=='$EFS_NAME']].FileSystemId | [0]" \
  --output text --region "$REGION" 2>/dev/null)

if [[ "$EFS_ID" == "None" || -z "$EFS_ID" ]]; then
  EFS_ID=$(aws efs create-file-system \
    --performance-mode generalPurpose \
    --throughput-mode bursting \
    --tags Key=Name,Value="$EFS_NAME" \
    --query "FileSystemId" --output text --region "$REGION")
  info "Created EFS filesystem: $EFS_ID"

  info "Waiting for EFS to become available..."
  while true; do
    state=$(aws efs describe-file-systems \
      --file-system-id "$EFS_ID" \
      --query "FileSystems[0].LifeCycleState" --output text --region "$REGION" 2>/dev/null)
    [[ "$state" == "available" ]] && break
    sleep 5
  done
  info "EFS is available"
else
  warn "EFS filesystem '$EFS_NAME' already exists: $EFS_ID"
fi

# One mount target per subnet so ECS tasks in any AZ can reach EFS
for subnet in "${SUBNET_ARRAY[@]}"; do
  existing_mt=$(aws efs describe-mount-targets \
    --file-system-id "$EFS_ID" \
    --query "MountTargets[?SubnetId=='$subnet'].MountTargetId | [0]" \
    --output text --region "$REGION" 2>/dev/null)
  if [[ "$existing_mt" == "None" || -z "$existing_mt" ]]; then
    aws efs create-mount-target \
      --file-system-id "$EFS_ID" \
      --subnet-id "$subnet" \
      --security-groups "$SG_EFS" \
      --region "$REGION" > /dev/null
    info "Created EFS mount target in subnet $subnet"
  else
    warn "Mount target already exists in subnet $subnet: $existing_mt"
  fi
done

# Access point for uploaded PDF documents (/documents path, uid/gid 1000)
AP_DOCS=$(aws efs describe-access-points \
  --query "AccessPoints[?FileSystemId=='$EFS_ID' && RootDirectory.Path=='/documents'].AccessPointId | [0]" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$AP_DOCS" == "None" || -z "$AP_DOCS" ]]; then
  AP_DOCS=$(aws efs create-access-point \
    --file-system-id "$EFS_ID" \
    --posix-user Uid=1000,Gid=1000 \
    --root-directory "Path=/documents,CreationInfo={OwnerUid=1000,OwnerGid=1000,Permissions=755}" \
    --tags Key=Name,Value=sip-efs-documents \
    --query "AccessPointId" --output text --region "$REGION")
  info "Created EFS access point (documents): $AP_DOCS"
else
  warn "EFS access point (documents) already exists: $AP_DOCS"
fi

info "EFS setup complete — filesystem: $EFS_ID, docs AP: $AP_DOCS"


# =============================================================================
# Step 3 — ElastiCache Redis
# =============================================================================
# Redis serves as Celery's message broker (task queue) and result backend.
# The query API polls Redis via AsyncResult to check ingestion job status.
# cache.t3.micro is the smallest Redis node (~$12/month).
# =============================================================================
section "Step 3 — ElastiCache Redis"

existing_sg_group=$(aws elasticache describe-cache-subnet-groups \
  --cache-subnet-group-name "$REDIS_SUBNET_GROUP" \
  --query "CacheSubnetGroups[0].CacheSubnetGroupName" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_sg_group" == "$REDIS_SUBNET_GROUP" ]]; then
  warn "ElastiCache subnet group '$REDIS_SUBNET_GROUP' already exists — skipping"
else
  aws elasticache create-cache-subnet-group \
    --cache-subnet-group-name "$REDIS_SUBNET_GROUP" \
    --cache-subnet-group-description "SIP analyzer Redis subnet group" \
    --subnet-ids "${SUBNET_ARRAY[@]}" \
    --region "$REGION" > /dev/null
  info "Created ElastiCache subnet group: $REDIS_SUBNET_GROUP"
fi

existing_redis=$(aws elasticache describe-cache-clusters \
  --cache-cluster-id "$REDIS_CLUSTER_ID" \
  --query "CacheClusters[0].CacheClusterId" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_redis" == "$REDIS_CLUSTER_ID" ]]; then
  warn "Redis cluster '$REDIS_CLUSTER_ID' already exists — skipping"
else
  SG_REDIS=$(create_sg "sip-redis-sg" "SIP ElastiCache Redis inbound from ECS tasks")
  allow_ingress "$SG_REDIS" tcp 6379 "$SG_QUERY"
  allow_ingress "$SG_REDIS" tcp 6379 "$SG_WORKER"

  aws elasticache create-cache-cluster \
    --cache-cluster-id "$REDIS_CLUSTER_ID" \
    --cache-node-type cache.t3.micro \
    --engine redis \
    --engine-version "7.0" \
    --num-cache-nodes 1 \
    --cache-subnet-group-name "$REDIS_SUBNET_GROUP" \
    --security-group-ids "$SG_REDIS" \
    --region "$REGION" > /dev/null
  info "Created Redis cluster: $REDIS_CLUSTER_ID (provisioning, takes ~5 min)"
fi

info "Waiting for Redis cluster to become available..."
aws elasticache wait cache-cluster-available \
  --cache-cluster-id "$REDIS_CLUSTER_ID" \
  --region "$REGION"

REDIS_ENDPOINT=$(aws elasticache describe-cache-clusters \
  --cache-cluster-id "$REDIS_CLUSTER_ID" \
  --show-cache-node-info \
  --query "CacheClusters[0].CacheNodes[0].Endpoint.Address" \
  --output text --region "$REGION")
REDIS_URL="redis://${REDIS_ENDPOINT}:6379/0"
info "Redis endpoint: $REDIS_URL"


# =============================================================================
# Step 4 — RDS PostgreSQL + pgvector
# =============================================================================
# RDS PostgreSQL replaces the self-managed ChromaDB container. Benefits:
#   - Fully managed: backups, patching, failover handled by AWS
#   - pgvector extension enables vector similarity search
#   - ACID guarantees, proper FK constraints, no EFS volume needed for DB data
#   - Persistent storage across container restarts without EFS
#
# Instance: db.t3.micro (~$13/month), PostgreSQL 16, 20 GiB gp2 storage.
# Single-AZ, no Multi-AZ — appropriate for a low-volume single-user deployment.
#
# The DB password is auto-generated and stored in Secrets Manager so it never
# appears in source code. ECS tasks pull it via "secrets" in the task definition.
#
# pgvector is available on RDS PostgreSQL 15+ via CREATE EXTENSION vector.
# The Python app runs this automatically via PGVectorStore._ensure_schema().
# =============================================================================
section "Step 4 — RDS PostgreSQL + pgvector"

# DB subnet group: spans all subnets so RDS can be placed in any AZ
existing_db_subnet=$(aws rds describe-db-subnet-groups \
  --db-subnet-group-name "$RDS_SUBNET_GROUP" \
  --query "DBSubnetGroups[0].DBSubnetGroupName" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_db_subnet" == "$RDS_SUBNET_GROUP" ]]; then
  warn "RDS subnet group '$RDS_SUBNET_GROUP' already exists — skipping"
else
  aws rds create-db-subnet-group \
    --db-subnet-group-name "$RDS_SUBNET_GROUP" \
    --db-subnet-group-description "SIP analyzer RDS subnet group" \
    --subnet-ids "${SUBNET_ARRAY[@]}" \
    --region "$REGION" > /dev/null
  info "Created RDS subnet group: $RDS_SUBNET_GROUP"
fi

# Generate a random password for the DB master user.
# Stored in Secrets Manager — never printed to stdout.
RDS_PASSWORD=$(python3 -c "import secrets, string; print(''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32)))")

existing_rds=$(aws rds describe-db-instances \
  --db-instance-identifier "$RDS_INSTANCE_ID" \
  --query "DBInstances[0].DBInstanceIdentifier" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_rds" == "$RDS_INSTANCE_ID" ]]; then
  warn "RDS instance '$RDS_INSTANCE_ID' already exists — skipping creation"
  # Retrieve existing endpoint (don't overwrite the stored password)
  RDS_ENDPOINT=$(aws rds describe-db-instances \
    --db-instance-identifier "$RDS_INSTANCE_ID" \
    --query "DBInstances[0].Endpoint.Address" \
    --output text --region "$REGION")
  info "RDS endpoint: $RDS_ENDPOINT"

  # Retrieve DATABASE_URL from Secrets Manager (set when instance was first created)
  DATABASE_URL=$(aws secretsmanager get-secret-value \
    --secret-id "$RDS_SECRET_ID" \
    --query "SecretString" --output text --region "$REGION" 2>/dev/null || echo "")
  if [[ -z "$DATABASE_URL" ]]; then
    error "RDS exists but DATABASE_URL secret not found — run: aws secretsmanager get-secret-value --secret-id $RDS_SECRET_ID"
    exit 1
  fi
else
  # Create the RDS instance
  aws rds create-db-instance \
    --db-instance-identifier "$RDS_INSTANCE_ID" \
    --db-instance-class db.t3.micro \
    --engine postgres \
    --engine-version "16.3" \
    --master-username "$RDS_USERNAME" \
    --master-user-password "$RDS_PASSWORD" \
    --db-name "$RDS_DB_NAME" \
    --allocated-storage 20 \
    --storage-type gp2 \
    --no-multi-az \
    --no-publicly-accessible \
    --vpc-security-group-ids "$SG_RDS" \
    --db-subnet-group-name "$RDS_SUBNET_GROUP" \
    --backup-retention-period 0 \
    --no-deletion-protection \
    --region "$REGION" > /dev/null
  info "Created RDS instance: $RDS_INSTANCE_ID (provisioning, takes ~10 min)"

  info "Waiting for RDS to become available (this takes ~10 minutes)..."
  aws rds wait db-instance-available \
    --db-instance-identifier "$RDS_INSTANCE_ID" \
    --region "$REGION"

  RDS_ENDPOINT=$(aws rds describe-db-instances \
    --db-instance-identifier "$RDS_INSTANCE_ID" \
    --query "DBInstances[0].Endpoint.Address" \
    --output text --region "$REGION")
  info "RDS endpoint: $RDS_ENDPOINT"

  # Construct the DATABASE_URL and store in Secrets Manager
  DATABASE_URL="postgresql://${RDS_USERNAME}:${RDS_PASSWORD}@${RDS_ENDPOINT}:5432/${RDS_DB_NAME}"

  # Store or update the secret
  existing_secret=$(aws secretsmanager describe-secret \
    --secret-id "$RDS_SECRET_ID" \
    --query "ARN" --output text --region "$REGION" 2>/dev/null || echo "")
  if [[ -n "$existing_secret" && "$existing_secret" != "None" ]]; then
    aws secretsmanager put-secret-value \
      --secret-id "$RDS_SECRET_ID" \
      --secret-string "$DATABASE_URL" \
      --region "$REGION" > /dev/null
    info "Updated Secrets Manager secret: $RDS_SECRET_ID"
  else
    aws secretsmanager create-secret \
      --name "$RDS_SECRET_ID" \
      --description "PostgreSQL DATABASE_URL for SIP analyzer (pgvector)" \
      --secret-string "$DATABASE_URL" \
      --region "$REGION" > /dev/null
    info "Created Secrets Manager secret: $RDS_SECRET_ID"
  fi
fi

# Retrieve the secret ARN for use in task definitions
SECRET_ARN_DATABASE=$(aws secretsmanager describe-secret \
  --secret-id "$RDS_SECRET_ID" \
  --query "ARN" --output text --region "$REGION")
info "Database secret ARN: $SECRET_ARN_DATABASE"


# =============================================================================
# Step 5 — CloudWatch Log Groups
# =============================================================================
section "Step 5 — CloudWatch Log Groups"

create_log_group() {
  local name="$1"
  aws logs create-log-group --log-group-name "$name" --region "$REGION" 2>/dev/null \
    && info "Created log group: $name" \
    || warn "Log group '$name' already exists — skipping"
  aws logs put-retention-policy \
    --log-group-name "$name" \
    --retention-in-days 30 \
    --region "$REGION" 2>/dev/null
}

create_log_group "$LOG_GROUP_QUERY"
create_log_group "$LOG_GROUP_INGESTION"
create_log_group "$LOG_GROUP_WORKER"


# =============================================================================
# Step 6 — Application Load Balancer
# =============================================================================
section "Step 6 — Application Load Balancer"

ALB_ARN=$(aws elbv2 describe-load-balancers \
  --names "$ALB_NAME" \
  --query "LoadBalancers[0].LoadBalancerArn" \
  --output text --region "$REGION" 2>/dev/null)

if [[ "$ALB_ARN" == "None" || -z "$ALB_ARN" ]]; then
  ALB_ARN=$(aws elbv2 create-load-balancer \
    --name "$ALB_NAME" \
    --subnets "${SUBNET_ARRAY[@]}" \
    --security-groups "$SG_ALB" \
    --scheme internet-facing \
    --type application \
    --ip-address-type ipv4 \
    --query "LoadBalancers[0].LoadBalancerArn" \
    --output text --region "$REGION")
  info "Created ALB: $ALB_ARN"
else
  warn "ALB '$ALB_NAME' already exists: $ALB_ARN"
fi

ALB_DNS=$(aws elbv2 describe-load-balancers \
  --load-balancer-arns "$ALB_ARN" \
  --query "LoadBalancers[0].DNSName" \
  --output text --region "$REGION")
info "ALB DNS: $ALB_DNS"

TG_ARN=$(aws elbv2 describe-target-groups \
  --names "$TARGET_GROUP_NAME" \
  --query "TargetGroups[0].TargetGroupArn" \
  --output text --region "$REGION" 2>/dev/null)

if [[ "$TG_ARN" == "None" || -z "$TG_ARN" ]]; then
  TG_ARN=$(aws elbv2 create-target-group \
    --name "$TARGET_GROUP_NAME" \
    --protocol HTTP \
    --port 8000 \
    --vpc-id "$VPC_ID" \
    --target-type ip \
    --health-check-path "/health" \
    --health-check-interval-seconds 30 \
    --healthy-threshold-count 2 \
    --unhealthy-threshold-count 3 \
    --query "TargetGroups[0].TargetGroupArn" \
    --output text --region "$REGION")
  info "Created target group: $TG_ARN"
else
  warn "Target group '$TARGET_GROUP_NAME' already exists: $TG_ARN"
fi

# Ingestion service target group (port 8001)
TG_INGESTION_ARN=$(aws elbv2 describe-target-groups \
  --names "$TARGET_GROUP_INGESTION_NAME" \
  --query "TargetGroups[0].TargetGroupArn" \
  --output text --region "$REGION" 2>/dev/null)

if [[ "$TG_INGESTION_ARN" == "None" || -z "$TG_INGESTION_ARN" ]]; then
  TG_INGESTION_ARN=$(aws elbv2 create-target-group \
    --name "$TARGET_GROUP_INGESTION_NAME" \
    --protocol HTTP \
    --port 8001 \
    --vpc-id "$VPC_ID" \
    --target-type ip \
    --health-check-path "/health" \
    --health-check-interval-seconds 30 \
    --healthy-threshold-count 2 \
    --unhealthy-threshold-count 3 \
    --query "TargetGroups[0].TargetGroupArn" \
    --output text --region "$REGION")
  info "Created ingestion target group: $TG_INGESTION_ARN"
else
  warn "Target group '$TARGET_GROUP_INGESTION_NAME' already exists: $TG_INGESTION_ARN"
fi

LISTENER_ARN=$(aws elbv2 describe-listeners \
  --load-balancer-arn "$ALB_ARN" \
  --query "Listeners[?Port==\`80\`].ListenerArn | [0]" \
  --output text --region "$REGION" 2>/dev/null)

if [[ "$LISTENER_ARN" == "None" || -z "$LISTENER_ARN" ]]; then
  LISTENER_ARN=$(aws elbv2 create-listener \
    --load-balancer-arn "$ALB_ARN" \
    --protocol HTTP \
    --port 80 \
    --default-actions Type=forward,TargetGroupArn="$TG_ARN" \
    --query "Listeners[0].ListenerArn" \
    --output text --region "$REGION")
  info "Created ALB listener (HTTP:80 → query target group)"
else
  warn "ALB listener already exists — skipping"
fi

# Path-based routing rules: /api/documents* and /api/bundles* → ingestion service.
# These are priority 10 and 20 — lower number = higher priority, evaluated before
# the default rule (which forwards everything else to the query target group).
add_listener_rule() {
  local priority="$1" path="$2"
  local existing
  existing=$(aws elbv2 describe-rules \
    --listener-arn "$LISTENER_ARN" \
    --query "Rules[?Priority==\`$priority\`].RuleArn | [0]" \
    --output text --region "$REGION" 2>/dev/null)
  if [[ "$existing" != "None" && -n "$existing" ]]; then
    warn "Listener rule priority $priority already exists — skipping"
  else
    aws elbv2 create-rule \
      --listener-arn "$LISTENER_ARN" \
      --priority "$priority" \
      --conditions "[{\"Field\":\"path-pattern\",\"Values\":[\"$path\"]}]" \
      --actions "[{\"Type\":\"forward\",\"TargetGroupArn\":\"$TG_INGESTION_ARN\"}]" \
      --region "$REGION" > /dev/null
    info "Created listener rule: $path → ingestion service (priority $priority)"
  fi
}

add_listener_rule 10 "/api/documents*"
add_listener_rule 20 "/api/bundles*"


# =============================================================================
# Step 7 — ECS Cluster
# =============================================================================
section "Step 7 — ECS Cluster"

# Ensure the ECS service-linked role exists (needed on first ECS use in an account)
aws iam create-service-linked-role --aws-service-name ecs.amazonaws.com 2>/dev/null \
  && info "Created ECS service-linked role" \
  || info "ECS service-linked role already exists"

existing_cluster=$(aws ecs describe-clusters \
  --clusters "$CLUSTER_NAME" \
  --query "clusters[?status=='ACTIVE'].clusterName | [0]" \
  --output text --region "$REGION" 2>/dev/null)

if [[ "$existing_cluster" == "$CLUSTER_NAME" ]]; then
  warn "ECS cluster '$CLUSTER_NAME' already exists — skipping"
else
  aws ecs create-cluster \
    --cluster-name "$CLUSTER_NAME" \
    --capacity-providers FARGATE FARGATE_SPOT \
    --default-capacity-provider-strategy \
      capacityProvider=FARGATE,weight=1 \
    --region "$REGION" > /dev/null
  info "Created ECS cluster: $CLUSTER_NAME"
fi


# =============================================================================
# Step 8 — ECS Task Definitions
# =============================================================================
# Two task definitions (no ChromaDB service — pgvector runs inside RDS):
#
#   sip-query   — FastAPI query API (uvicorn).
#                 Mounts EFS /documents at /app/data/documents.
#                 512 CPU / 1024 MiB.
#
#   sip-worker  — Celery ingestion worker.
#                 Mounts EFS /documents at /app/data/documents.
#                 1024 CPU / 2048 MiB — PDF parsing needs more RAM.
#
# Both pull DATABASE_URL from Secrets Manager at launch. The app calls
# CREATE EXTENSION IF NOT EXISTS vector on first connection, so pgvector
# is enabled automatically without any manual RDS setup step.
# =============================================================================
section "Step 8 — ECS Task Definitions"

EXECUTION_ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/sip-ecs-execution-role"
TASK_ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/sip-ecs-task-role"

SECRET_ARN_ANTHROPIC=$(aws secretsmanager describe-secret \
  --secret-id "sip/anthropic-api-key" \
  --query "ARN" --output text --region "$REGION")
SECRET_ARN_VOYAGE=$(aws secretsmanager describe-secret \
  --secret-id "sip/voyage-api-key" \
  --query "ARN" --output text --region "$REGION")

info "Anthropic secret ARN : $SECRET_ARN_ANTHROPIC"
info "Voyage secret ARN    : $SECRET_ARN_VOYAGE"
info "Database secret ARN  : $SECRET_ARN_DATABASE"

# ── Query service task definition ─────────────────────────────────────────────
aws ecs register-task-definition --region "$REGION" --cli-input-json "$(cat <<EOF
{
  "family": "${TASK_DEF_QUERY}",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "executionRoleArn": "${EXECUTION_ROLE_ARN}",
  "taskRoleArn": "${TASK_ROLE_ARN}",
  "cpu": "512",
  "memory": "1024",
  "volumes": [
    {
      "name": "documents",
      "efsVolumeConfiguration": {
        "fileSystemId": "${EFS_ID}",
        "transitEncryption": "ENABLED",
        "authorizationConfig": {
          "accessPointId": "${AP_DOCS}",
          "iam": "DISABLED"
        }
      }
    }
  ],
  "containerDefinitions": [
    {
      "name": "query",
      "image": "${ECR_REGISTRY}/sip-analyzer:latest",
      "essential": true,
      "portMappings": [
        { "containerPort": 8000, "protocol": "tcp" }
      ],
      "environment": [
        { "name": "EMBEDDING_PROVIDER", "value": "voyage" },
        { "name": "REDIS_URL",          "value": "${REDIS_URL}" },
        { "name": "DATA_DIR",           "value": "/app/data" },
        { "name": "UPLOAD_DIR",         "value": "/app/data/documents" },
        { "name": "LOG_LEVEL",          "value": "INFO" }
      ],
      "secrets": [
        { "name": "ANTHROPIC_API_KEY", "valueFrom": "${SECRET_ARN_ANTHROPIC}" },
        { "name": "VOYAGE_API_KEY",    "valueFrom": "${SECRET_ARN_VOYAGE}"    },
        { "name": "DATABASE_URL",      "valueFrom": "${SECRET_ARN_DATABASE}"  }
      ],
      "mountPoints": [
        {
          "sourceVolume": "documents",
          "containerPath": "/app/data/documents",
          "readOnly": false
        }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group":         "${LOG_GROUP_QUERY}",
          "awslogs-region":        "${REGION}",
          "awslogs-stream-prefix": "ecs"
        }
      },
      "healthCheck": {
        "command": ["CMD-SHELL", "curl -f http://localhost:8000/health || exit 1"],
        "interval": 30,
        "timeout":  5,
        "retries":  3,
        "startPeriod": 20
      }
    }
  ]
}
EOF
)" > /dev/null
info "Registered task definition: $TASK_DEF_QUERY"

# ── Ingestion HTTP service task definition ─────────────────────────────────────
# Handles document/bundle management API (port 8001). Needs EFS for PDF uploads
# and PyMuPDF for document registry reads (hence libgl1 in Dockerfile.ingestion).
aws ecs register-task-definition --region "$REGION" --cli-input-json "$(cat <<EOF
{
  "family": "${TASK_DEF_INGESTION}",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "executionRoleArn": "${EXECUTION_ROLE_ARN}",
  "taskRoleArn": "${TASK_ROLE_ARN}",
  "cpu": "512",
  "memory": "1024",
  "volumes": [
    {
      "name": "documents",
      "efsVolumeConfiguration": {
        "fileSystemId": "${EFS_ID}",
        "transitEncryption": "ENABLED",
        "authorizationConfig": {
          "accessPointId": "${AP_DOCS}",
          "iam": "DISABLED"
        }
      }
    }
  ],
  "containerDefinitions": [
    {
      "name": "ingestion",
      "image": "${ECR_REGISTRY}/sip-ingestion:latest",
      "essential": true,
      "portMappings": [
        { "containerPort": 8001, "protocol": "tcp" }
      ],
      "environment": [
        { "name": "EMBEDDING_PROVIDER", "value": "voyage" },
        { "name": "REDIS_URL",          "value": "${REDIS_URL}" },
        { "name": "DATA_DIR",           "value": "/app/data" },
        { "name": "UPLOAD_DIR",         "value": "/app/data/documents" },
        { "name": "LOG_FORMAT",         "value": "json" },
        { "name": "RETRIEVAL_RANK_LOG_SINK", "value": "stdout" }
      ],
      "secrets": [
        { "name": "ANTHROPIC_API_KEY", "valueFrom": "${SECRET_ARN_ANTHROPIC}" },
        { "name": "VOYAGE_API_KEY",    "valueFrom": "${SECRET_ARN_VOYAGE}"    },
        { "name": "DATABASE_URL",      "valueFrom": "${SECRET_ARN_DATABASE}"  }
      ],
      "mountPoints": [
        {
          "sourceVolume": "documents",
          "containerPath": "/app/data/documents",
          "readOnly": false
        }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group":         "${LOG_GROUP_INGESTION}",
          "awslogs-region":        "${REGION}",
          "awslogs-stream-prefix": "ecs"
        }
      },
      "healthCheck": {
        "command": ["CMD-SHELL", "curl -f http://localhost:8001/health || exit 1"],
        "interval": 30,
        "timeout":  5,
        "retries":  3,
        "startPeriod": 20
      }
    }
  ]
}
EOF
)" > /dev/null
info "Registered task definition: $TASK_DEF_INGESTION"

# ── Worker task definition ─────────────────────────────────────────────────────
# More CPU/RAM because PDF parsing (PyMuPDF) and entity extraction are heavy.
# FARGATE_SPOT reduces worker cost by up to 70% — Celery retries interrupted tasks.
aws ecs register-task-definition --region "$REGION" --cli-input-json "$(cat <<EOF
{
  "family": "${TASK_DEF_WORKER}",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "executionRoleArn": "${EXECUTION_ROLE_ARN}",
  "taskRoleArn": "${TASK_ROLE_ARN}",
  "cpu": "1024",
  "memory": "2048",
  "volumes": [
    {
      "name": "documents",
      "efsVolumeConfiguration": {
        "fileSystemId": "${EFS_ID}",
        "transitEncryption": "ENABLED",
        "authorizationConfig": {
          "accessPointId": "${AP_DOCS}",
          "iam": "DISABLED"
        }
      }
    }
  ],
  "containerDefinitions": [
    {
      "name": "worker",
      "image": "${ECR_REGISTRY}/sip-worker:latest",
      "essential": true,
      "environment": [
        { "name": "EMBEDDING_PROVIDER", "value": "voyage" },
        { "name": "REDIS_URL",          "value": "${REDIS_URL}" },
        { "name": "DATA_DIR",           "value": "/app/data" },
        { "name": "UPLOAD_DIR",         "value": "/app/data/documents" },
        { "name": "LOG_FORMAT",         "value": "json" }
      ],
      "secrets": [
        { "name": "ANTHROPIC_API_KEY", "valueFrom": "${SECRET_ARN_ANTHROPIC}" },
        { "name": "VOYAGE_API_KEY",    "valueFrom": "${SECRET_ARN_VOYAGE}"    },
        { "name": "DATABASE_URL",      "valueFrom": "${SECRET_ARN_DATABASE}"  }
      ],
      "mountPoints": [
        {
          "sourceVolume": "documents",
          "containerPath": "/app/data/documents",
          "readOnly": false
        }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group":         "${LOG_GROUP_WORKER}",
          "awslogs-region":        "${REGION}",
          "awslogs-stream-prefix": "ecs"
        }
      }
    }
  ]
}
EOF
)" > /dev/null
info "Registered task definition: $TASK_DEF_WORKER"


# =============================================================================
# Step 9 — ECS Services
# =============================================================================
# Query and worker services. Both start with desired_count=1 immediately —
# no "update with CHROMA_HOST" step needed because DATABASE_URL comes from
# Secrets Manager and is injected at task launch.
# =============================================================================
section "Step 9 — ECS Services"

SUBNETS_CSV=$(IFS=','; echo "${SUBNET_ARRAY[*]}")

# Query service — registered with the ALB target group
existing_query=$(aws ecs describe-services \
  --cluster "$CLUSTER_NAME" \
  --services "$SERVICE_QUERY" \
  --query "services[?status=='ACTIVE'].serviceName | [0]" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_query" == "$SERVICE_QUERY" ]]; then
  warn "ECS service '$SERVICE_QUERY' already exists — skipping"
else
  aws ecs create-service \
    --cluster "$CLUSTER_NAME" \
    --service-name "$SERVICE_QUERY" \
    --task-definition "$TASK_DEF_QUERY" \
    --desired-count 1 \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS_CSV],securityGroups=[$SG_QUERY],assignPublicIp=ENABLED}" \
    --load-balancers "targetGroupArn=$TG_ARN,containerName=query,containerPort=8000" \
    --health-check-grace-period-seconds 60 \
    --region "$REGION" > /dev/null
  info "Created ECS service: $SERVICE_QUERY (desired=1, registered with ALB)"
fi

# Ingestion HTTP service — registered with the ingestion ALB target group
existing_ingestion=$(aws ecs describe-services \
  --cluster "$CLUSTER_NAME" \
  --services "$SERVICE_INGESTION" \
  --query "services[?status=='ACTIVE'].serviceName | [0]" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_ingestion" == "$SERVICE_INGESTION" ]]; then
  warn "ECS service '$SERVICE_INGESTION' already exists — skipping"
else
  aws ecs create-service \
    --cluster "$CLUSTER_NAME" \
    --service-name "$SERVICE_INGESTION" \
    --task-definition "$TASK_DEF_INGESTION" \
    --desired-count 1 \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS_CSV],securityGroups=[$SG_INGESTION],assignPublicIp=ENABLED}" \
    --load-balancers "targetGroupArn=$TG_INGESTION_ARN,containerName=ingestion,containerPort=8001" \
    --health-check-grace-period-seconds 60 \
    --region "$REGION" > /dev/null
  info "Created ECS service: $SERVICE_INGESTION (desired=1, registered with ALB)"
fi

# Worker service — no inbound, no ALB
existing_worker=$(aws ecs describe-services \
  --cluster "$CLUSTER_NAME" \
  --services "$SERVICE_WORKER" \
  --query "services[?status=='ACTIVE'].serviceName | [0]" \
  --output text --region "$REGION" 2>/dev/null)
if [[ "$existing_worker" == "$SERVICE_WORKER" ]]; then
  warn "ECS service '$SERVICE_WORKER' already exists — skipping"
else
  aws ecs create-service \
    --cluster "$CLUSTER_NAME" \
    --service-name "$SERVICE_WORKER" \
    --task-definition "$TASK_DEF_WORKER" \
    --desired-count 1 \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS_CSV],securityGroups=[$SG_WORKER],assignPublicIp=ENABLED}" \
    --region "$REGION" > /dev/null
  info "Created ECS service: $SERVICE_WORKER (desired=1)"
fi


# =============================================================================
# Summary
# =============================================================================
section "Done — summary"

cat <<SUMMARY

Infrastructure provisioned:
  EFS filesystem : $EFS_ID
    - Docs AP    : $AP_DOCS  (mounted at /app/data/documents in query + worker)
  Redis          : $REDIS_URL
  RDS PostgreSQL : $RDS_ENDPOINT (pgvector enabled on first app connection)
  ALB DNS        : $ALB_DNS
  ECS cluster    : $CLUSTER_NAME

ECS services started (desired=1):
  $SERVICE_QUERY      — query API behind ALB (port 8000)
  $SERVICE_INGESTION  — ingestion HTTP API behind ALB (port 8001)
  $SERVICE_WORKER     — Celery ingestion worker

━━━ NEXT STEPS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. Wait ~2 minutes for the ECS tasks to start and pass health checks:

     aws ecs describe-services --cluster $CLUSTER_NAME \\
       --services $SERVICE_QUERY $SERVICE_WORKER --region $REGION

2. The query API will be reachable at:

     http://$ALB_DNS

3. Push the Docker images if you haven't yet (pgvector migration requires
   new images with psycopg2-binary instead of chromadb):

     ./scripts/aws/push_images.sh   (or re-run your ECR push commands)

4. Deploy the frontends to Vercel pointing at the ALB URL above.

5. Re-ingest your document via the ingestion app.

SUMMARY
