#!/usr/bin/env bash
# Bootstrap the persistent control-plane EC2 resources from the default node (todo 5093).
# Creates or reconciles the SSH key pair, IAM role/instance profile, security group,
# EC2 instance and the roy service user, then writes CONTROL_PLANE_* into the repo .env.
#
# Usage:
#   scripts/control-plane-bootstrap.sh
#   scripts/control-plane-bootstrap.sh --dry-run
#   scripts/control-plane-bootstrap.sh --update-env
#
# Modes:
#   (default)     idempotent apply: create/reuse resources, initialize roy, write .env
#   --dry-run     read-only precheck; prints existing resources and planned actions
#   --update-env  write existing control-plane values into repo .env (no AWS mutation)

set -euo pipefail

STACK="${STACK_NAME:-y-agent}"
AWS_REGION="${AWS_REGION:-us-east-1}"
WORKSPACE="${Y_AGENT_WORKSPACE:-/Users/roy/luohy15}"
ENV_FILE="${CONTROL_PLANE_ENV_FILE:-${WORKSPACE}/code/y-agent/.env}"
SSH_DIR="${WORKSPACE}/.ssh"
SSH_KEY_PATH="${CONTROL_PLANE_SSH_KEY_PATH:-${SSH_DIR}/control-plane_roy}"
KEY_NAME="y-agent-control-plane"
ROLE_NAME="y-agent-control-plane-role"
PROFILE_NAME="y-agent-control-plane-profile"
POLICY_NAME="control-plane-runtime"
SG_NAME="y-agent-control-plane-sg"
INSTANCE_NAME="y-agent-control-plane"
INSTANCE_TYPE="t3.large"
VPC_ID="vpc-04b58946c3617aa84"
SUBNET_ID="subnet-0e04602e80146c73a"
DEFAULT_NODE_SG="sg-03d4742d244d92efb"
CLOUDFRONT_PREFIX_LIST="pl-3b927c52"
RDS_PROXY_SG="sg-0ec58d39ec624d860"
RDS_PROXY_PORT="5432"
SERVICE_USER=roy
ROOT_VOLUME_GB=30
MODE="apply"

usage() {
  cat >&2 <<'EOF'
Usage: scripts/control-plane-bootstrap.sh [options]

Options:
  --dry-run         read-only precheck; prints existing resources and planned actions
  --update-env      write existing control-plane values into repo .env (no AWS mutations)
  --stack NAME      CloudFormation stack name (default: y-agent)
  --region REGION   AWS region (default: us-east-1)
  -h, --help        show this help

Default apply is idempotent and can be re-run after a partial failure.
EOF
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) [ "$MODE" = "apply" ] || usage; MODE="dry-run"; shift ;;
    --update-env) [ "$MODE" = "apply" ] || usage; MODE="update-env"; shift ;;
    --stack) [ $# -ge 2 ] || usage; STACK="$2"; shift 2 ;;
    --region) [ $# -ge 2 ] || usage; AWS_REGION="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage ;;
  esac
done

aws_cli() {
  aws --region "$AWS_REGION" --no-cli-pager "$@"
}

require_tools() {
  local cmd
  for cmd in aws jq ssh ssh-keygen; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      echo "ERROR: ${cmd} is required" >&2
      exit 1
    fi
  done
}

env_value() {
  local raw="$1" parsed
  if parsed="$(printf '%s' "$raw" | jq -r 'if type == "string" then . else empty end' 2>/dev/null)"; then
    printf '%s' "$parsed"
    return 0
  fi
  case "$raw" in
    \"*\") raw="${raw:1:${#raw}-2}" ;;
    \'*\') raw="${raw:1:${#raw}-2}" ;;
  esac
  printf '%s' "$raw"
}

env_text_value() {
  local text="$1" key="$2" line raw
  line="$(printf '%s\n' "$text" | awk -v k="$key" 'index($0, k "=") == 1 { print; exit }')"
  [ -n "$line" ] || return 0
  raw="${line#*=}"
  raw="${raw%$'\r'}"
  env_value "$raw"
}

load_stack_context() {
  local caller stack_json runtime_env runtime_status
  caller="$(aws --no-cli-pager sts get-caller-identity --query '[Account,Arn]' --output text)" || {
    echo "ERROR: unable to load AWS caller identity" >&2
    exit 1
  }
  read -r ACCOUNT_ID CALLER_ARN <<< "$caller"
  PARTITION="$(printf '%s' "$CALLER_ARN" | cut -d: -f2)"
  PARTITION="${PARTITION:-aws}"

  if ! stack_json="$(aws_cli cloudformation describe-stacks --stack-name "$STACK" --output json 2>/dev/null)"; then
    echo "ERROR: CloudFormation stack ${STACK} not found in ${AWS_REGION}" >&2
    exit 1
  fi

  # Both values were Lambda-era stack parameters; the runtime env file is the
  # authoritative source now that template.yaml no longer defines them.
  Y_AGENT_S3_BUCKET=""
  TENANT_MASTER_KEY_PARAMETER=""
  resolve_instance
  if [ -n "$INSTANCE_ID" ]; then
    if runtime_env="$(ssh_roy 'if sudo -n test -f /etc/y-agent/control-plane.env; then sudo -n cat /etc/y-agent/control-plane.env; else exit 44; fi' 2>/dev/null)"; then
      runtime_status=0
    else
      runtime_status=$?
    fi
    case "$runtime_status" in
      0)
        Y_AGENT_S3_BUCKET="$(env_text_value "$runtime_env" "Y_AGENT_S3_BUCKET")"
        TENANT_MASTER_KEY_PARAMETER="$(env_text_value "$runtime_env" "Y_AGENT_TENANT_MASTER_KEY_PARAMETER")"
        ;;
      44) ;;
      *)
        echo "ERROR: unable to read /etc/y-agent/control-plane.env from control plane ${INSTANCE_ID}" >&2
        exit 1
        ;;
    esac
  fi

  JOB_QUEUE_ARN="$(printf '%s' "$stack_json" | jq -r '(.Stacks[0].Outputs // []) | map(select(.OutputKey == "JobQueueArn")) | .[0].OutputValue // ""')"
  if [ -z "$JOB_QUEUE_ARN" ] || [ "$JOB_QUEUE_ARN" = "None" ]; then
    JOB_QUEUE_ARN="arn:${PARTITION}:sqs:${AWS_REGION}:${ACCOUNT_ID}:${STACK}-job-queue"
  fi
  CACHE_TABLE_NAME="$(printf '%s' "$stack_json" | jq -r '(.Stacks[0].Outputs // []) | map(select(.OutputKey == "CacheTableName")) | .[0].OutputValue // ""')"
  if [ -z "$CACHE_TABLE_NAME" ] || [ "$CACHE_TABLE_NAME" = "None" ]; then
    CACHE_TABLE_NAME="${STACK}-jobs"
  fi
  CACHE_TABLE_ARN="arn:${PARTITION}:dynamodb:${AWS_REGION}:${ACCOUNT_ID}:table/${CACHE_TABLE_NAME}"
}

build_role_policy() {
  jq -n \
    --arg partition "$PARTITION" \
    --arg region "$AWS_REGION" \
    --arg account "$ACCOUNT_ID" \
    --arg job_queue_arn "$JOB_QUEUE_ARN" \
    --arg table_arn "$CACHE_TABLE_ARN" \
    --arg link_bucket "$Y_AGENT_S3_BUCKET" \
    --arg tenant_param "$TENANT_MASTER_KEY_PARAMETER" '
    def bucket_resources($b): ["arn:\($partition):s3:::\($b)", "arn:\($partition):s3:::\($b)/*"];
    {
      Version: "2012-10-17",
      Statement: (
        [
          {
            Sid: "Ec2NodeLifecycle",
            Effect: "Allow",
            Action: ["ec2:StartInstances", "ec2:StopInstances", "ec2:DescribeInstances", "ec2:DescribeInstanceStatus"],
            Resource: "*"
          },
          {
            Sid: "SqsQueues",
            Effect: "Allow",
            Action: ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"],
            Resource: [$job_queue_arn]
          },
          {
            Sid: "JobStateTable",
            Effect: "Allow",
            Action: ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:Scan"],
            Resource: $table_arn
          },
          {
            Sid: "CloudWatchMetrics",
            Effect: "Allow",
            Action: ["cloudwatch:PutMetricData"],
            Resource: "*"
          }
        ]
        + (if $link_bucket != "" then [{
            Sid: "LinkContentBucket",
            Effect: "Allow",
            Action: ["s3:ListBucket", "s3:ListBucketVersions", "s3:GetObject", "s3:GetObjectVersion", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:GetBucketPublicAccessBlock", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration"],
            Resource: bucket_resources($link_bucket)
          }] else [] end)
        + (if $tenant_param != "" then [
            {
              Sid: "TenantMasterKeyRead",
              Effect: "Allow",
              Action: ["ssm:GetParameter", "ssm:GetParameters"],
              Resource: "arn:\($partition):ssm:\($region):\($account):parameter\($tenant_param)"
            },
            {
              Sid: "KmsDecryptForSsm",
              Effect: "Allow",
              Action: "kms:Decrypt",
              Resource: "*",
              Condition: {StringEquals: {"kms:ViaService": "ssm.\($region).amazonaws.com"}}
            }
          ] else [] end)
      )
    }'
}

find_key_pair() {
  aws_cli ec2 describe-key-pairs --key-names "$KEY_NAME" --query 'KeyPairs[].KeyName' --output text 2>/dev/null \
    | tr '\t' '\n' | grep -qx "$KEY_NAME"
}

find_role() {
  aws_cli iam get-role --role-name "$ROLE_NAME" >/dev/null 2>&1
}

find_instance_profile() {
  aws_cli iam get-instance-profile --instance-profile-name "$PROFILE_NAME" >/dev/null 2>&1
}

find_security_group() {
  aws_cli ec2 describe-security-groups \
    --filters "Name=group-name,Values=${SG_NAME}" "Name=vpc-id,Values=${VPC_ID}" \
    --query 'SecurityGroups[0].GroupId' --output text 2>/dev/null | tr -d '\r' || true
}

find_instance_row() {
  aws_cli ec2 describe-instances \
    --filters "Name=tag:Name,Values=${INSTANCE_NAME}" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[].[InstanceId,State.Name,PrivateDnsName]' \
    --output json
}

resolve_instance() {
  local rows count
  rows="$(find_instance_row)"
  count="$(printf '%s' "$rows" | jq 'length')"
  if [ "$count" -gt 1 ]; then
    echo "ERROR: multiple ${INSTANCE_NAME} instances found: $(printf '%s' "$rows" | jq -r '.[].InstanceId' | paste -sd, -)" >&2
    exit 1
  fi
  if [ "$count" -eq 0 ]; then
    return 0
  fi
  INSTANCE_ID="$(printf '%s' "$rows" | jq -r '.[0][0]')"
  INSTANCE_STATE="$(printf '%s' "$rows" | jq -r '.[0][1]')"
  INSTANCE_DNS="$(printf '%s' "$rows" | jq -r '.[0][2]')"
}

ensure_ssh_key() {
  if [ ! -f "$SSH_KEY_PATH" ]; then
    if [ "$MODE" = "dry-run" ]; then
      echo "would create ssh key ${SSH_KEY_PATH}"
      return 0
    fi
    install -d -m 0700 "$SSH_DIR"
    ssh-keygen -t ed25519 -N '' -C "$KEY_NAME" -f "$SSH_KEY_PATH" >/dev/null
    echo "created ssh key ${SSH_KEY_PATH}"
  else
    echo "reuse ssh key ${SSH_KEY_PATH}"
  fi
  [ "$MODE" = "dry-run" ] && return 0
  chmod 600 "$SSH_KEY_PATH"
  if [ ! -f "${SSH_KEY_PATH}.pub" ]; then
    ssh-keygen -y -f "$SSH_KEY_PATH" > "${SSH_KEY_PATH}.pub"
  fi
  chmod 644 "${SSH_KEY_PATH}.pub"
}

ensure_key_pair() {
  if find_key_pair; then
    echo "reuse EC2 key pair ${KEY_NAME}"
    return 0
  fi
  if [ "$MODE" = "dry-run" ]; then
    echo "would import EC2 key pair ${KEY_NAME} from ${SSH_KEY_PATH}.pub"
    return 0
  fi
  aws_cli ec2 import-key-pair \
    --key-name "$KEY_NAME" \
    --public-key-material "fileb://${SSH_KEY_PATH}.pub" >/dev/null
  echo "imported EC2 key pair ${KEY_NAME}"
}

ensure_role() {
  local trust_document
  trust_document='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
  if find_role; then
    echo "reuse IAM role ${ROLE_NAME}"
    if [ "$MODE" = "dry-run" ]; then
      echo "would update role policy ${POLICY_NAME} and ensure AmazonSSMManagedInstanceCore"
      return 0
    fi
    aws_cli iam update-assume-role-policy \
      --role-name "$ROLE_NAME" \
      --policy-document "$trust_document" >/dev/null
  else
    if [ "$MODE" = "dry-run" ]; then
      echo "would create IAM role ${ROLE_NAME} with prefix-list and stack-scoped runtime policy"
      return 0
    fi
    aws_cli iam create-role \
      --role-name "$ROLE_NAME" \
      --assume-role-policy-document "$trust_document" \
      --description "y-agent persistent control plane EC2 (todo 5093)" >/dev/null
    echo "created IAM role ${ROLE_NAME}"
  fi
  aws_cli iam attach-role-policy \
    --role-name "$ROLE_NAME" \
    --policy-arn "arn:${PARTITION}:iam::aws:policy/AmazonSSMManagedInstanceCore" >/dev/null
  aws_cli iam put-role-policy \
    --role-name "$ROLE_NAME" \
    --policy-name "$POLICY_NAME" \
    --policy-document "$ROLE_POLICY_JSON" >/dev/null
  echo "updated IAM role policy ${POLICY_NAME}"
}

ensure_instance_profile() {
  if find_instance_profile; then
    echo "reuse IAM instance profile ${PROFILE_NAME}"
  else
    if [ "$MODE" = "dry-run" ]; then
      echo "would create IAM instance profile ${PROFILE_NAME} with role ${ROLE_NAME}"
      return 0
    fi
    aws_cli iam create-instance-profile \
      --instance-profile-name "$PROFILE_NAME" \
      --path "/" >/dev/null
    echo "created IAM instance profile ${PROFILE_NAME}"
  fi
  [ "$MODE" = "dry-run" ] && return 0
  local attached attempt
  attached="$(aws_cli iam get-instance-profile \
    --instance-profile-name "$PROFILE_NAME" \
    --query 'InstanceProfile.Roles[].RoleName' --output text | tr '\t' '\n')"
  if ! printf '%s\n' "$attached" | grep -qx "$ROLE_NAME"; then
    attempt=0
    while ! aws_cli iam add-role-to-instance-profile \
      --instance-profile-name "$PROFILE_NAME" \
      --role-name "$ROLE_NAME" >/dev/null 2>&1; do
      attempt=$((attempt + 1))
      if [ "$attempt" -ge 10 ]; then
        echo "ERROR: unable to attach role ${ROLE_NAME} to instance profile ${PROFILE_NAME}" >&2
        exit 1
      fi
      sleep 1
    done
    echo "attached role ${ROLE_NAME} to instance profile ${PROFILE_NAME}"
  fi
}

sg_has_permission() {
  local sg_id="$1" perm_json="$2" existing
  existing="$(aws_cli ec2 describe-security-groups \
    --group-ids "$sg_id" \
    --query 'SecurityGroups[0].IpPermissions' --output json)"
  printf '%s' "$existing" | jq -e --argjson perm "$perm_json" '
    ($perm[0]) as $p
    | any(.[];
        (.IpProtocol == $p.IpProtocol)
        and (.FromPort == $p.FromPort)
        and (.ToPort == $p.ToPort)
        and ((($p.PrefixListIds // []) | length) == 0
             or any(.PrefixListIds[]?; .PrefixListId == $p.PrefixListIds[0].PrefixListId))
        and ((($p.UserIdGroupPairs // []) | length) == 0
             or any(.UserIdGroupPairs[]?; .GroupId == $p.UserIdGroupPairs[0].GroupId))
      )' >/dev/null
}

ensure_sg_ingress() {
  local sg_id="$1" perm_json="$2" description="$3"
  if sg_has_permission "$sg_id" "$perm_json"; then
    echo "reuse security group rule: ${description}"
    return 0
  fi
  if [ "$MODE" = "dry-run" ]; then
    echo "would add security group rule: ${description}"
    return 0
  fi
  aws_cli ec2 authorize-security-group-ingress \
    --group-id "$sg_id" \
    --ip-permissions "$perm_json" >/dev/null
  echo "added security group rule: ${description}"
}

ensure_security_group() {
  local perm_8080 perm_22 perm_rds
  perm_8080="$(jq -nc --arg prefix "$CLOUDFRONT_PREFIX_LIST" \
    '[{IpProtocol:"tcp",FromPort:8080,ToPort:8080,PrefixListIds:[{PrefixListId:$prefix}]}]')"
  perm_22="$(jq -nc --arg sg "$DEFAULT_NODE_SG" \
    '[{IpProtocol:"tcp",FromPort:22,ToPort:22,UserIdGroupPairs:[{GroupId:$sg}]}]')"

  if [ -z "$SECURITY_GROUP_ID" ] || [ "$SECURITY_GROUP_ID" = "None" ]; then
    if [ "$MODE" = "dry-run" ]; then
      echo "would create security group ${SG_NAME} in ${VPC_ID} with 8080 only from ${CLOUDFRONT_PREFIX_LIST} and 22 only from ${DEFAULT_NODE_SG}"
      echo "would add security group rule: ${RDS_PROXY_PORT} on RDS proxy SG ${RDS_PROXY_SG} from the new control plane SG"
      return 0
    fi
    SECURITY_GROUP_ID="$(aws_cli ec2 create-security-group \
      --group-name "$SG_NAME" \
      --description "y-agent persistent control plane (todo 5093)" \
      --vpc-id "$VPC_ID" \
      --tag-specifications "ResourceType=security-group,Tags=[{Key=Name,Value=${SG_NAME}}]" \
      --query 'GroupId' --output text)"
    echo "created security group ${SG_NAME} (${SECURITY_GROUP_ID})"
  else
    echo "reuse security group ${SG_NAME} (${SECURITY_GROUP_ID})"
  fi
  ensure_sg_ingress "$SECURITY_GROUP_ID" "$perm_8080" "8080 from prefix list ${CLOUDFRONT_PREFIX_LIST}"
  ensure_sg_ingress "$SECURITY_GROUP_ID" "$perm_22" "22 from default node SG ${DEFAULT_NODE_SG}"
  perm_rds="$(jq -nc --arg sg "$SECURITY_GROUP_ID" --argjson port "$RDS_PROXY_PORT" \
    '[{IpProtocol:"tcp",FromPort:$port,ToPort:$port,UserIdGroupPairs:[{GroupId:$sg}]}]')"
  ensure_sg_ingress "$RDS_PROXY_SG" "$perm_rds" "${RDS_PROXY_PORT} on RDS proxy SG ${RDS_PROXY_SG} from control plane SG ${SECURITY_GROUP_ID}"
}

resize_instance() {
  local original_type="$1" applied_type
  echo "resizing EC2 instance ${INSTANCE_ID} from ${original_type} to ${INSTANCE_TYPE} (stop -> modify -> start)"
  if [ "$INSTANCE_STATE" != "stopped" ]; then
    if ! aws_cli ec2 stop-instances --instance-ids "$INSTANCE_ID" >/dev/null; then
      echo "ERROR: unable to stop EC2 instance ${INSTANCE_ID} before resize; original type ${original_type} kept" >&2
      return 1
    fi
    aws_cli ec2 wait instance-stopped --instance-ids "$INSTANCE_ID"
  fi
  if ! aws_cli ec2 modify-instance-attribute \
    --instance-id "$INSTANCE_ID" \
    --instance-type "{\"Value\":\"${INSTANCE_TYPE}\"}"; then
    echo "ERROR: unable to resize EC2 instance ${INSTANCE_ID} to ${INSTANCE_TYPE}; original type ${original_type} kept" >&2
    if [ "$INSTANCE_STATE" = "running" ]; then
      aws_cli ec2 start-instances --instance-ids "$INSTANCE_ID" >/dev/null || true
      aws_cli ec2 wait instance-running --instance-ids "$INSTANCE_ID" || true
    fi
    return 1
  fi
  if ! aws_cli ec2 start-instances --instance-ids "$INSTANCE_ID" >/dev/null; then
    echo "ERROR: resized EC2 instance ${INSTANCE_ID} failed to start with type ${INSTANCE_TYPE}" >&2
    return 1
  fi
  if ! aws_cli ec2 wait instance-running --instance-ids "$INSTANCE_ID"; then
    echo "ERROR: resized EC2 instance ${INSTANCE_ID} did not reach running" >&2
    return 1
  fi
  if ! aws_cli ec2 wait instance-status-ok --instance-ids "$INSTANCE_ID"; then
    echo "ERROR: resized EC2 instance ${INSTANCE_ID} did not reach status ok (2/2)" >&2
    return 1
  fi
  applied_type="$(aws_cli ec2 describe-instances \
    --instance-ids "$INSTANCE_ID" \
    --query 'Reservations[0].Instances[0].InstanceType' --output text | tr -d '\r')"
  if [ "$applied_type" != "$INSTANCE_TYPE" ]; then
    echo "ERROR: EC2 instance ${INSTANCE_ID} type is ${applied_type} after resize, expected ${INSTANCE_TYPE}" >&2
    return 1
  fi
  echo "resized EC2 instance ${INSTANCE_ID} to ${INSTANCE_TYPE}"
}

resolve_root_volume() {
  ROOT_VOLUME_ID=""
  [ -n "$INSTANCE_ID" ] || return 0
  ROOT_VOLUME_ID="$(aws_cli ec2 describe-instances \
    --instance-ids "$INSTANCE_ID" \
    --query "Reservations[0].Instances[0].BlockDeviceMappings[?DeviceName=='/dev/xvda'].Ebs.VolumeId | [0]" \
    --output text 2>/dev/null | tr -d '\r')"
  case "$ROOT_VOLUME_ID" in None|"") ROOT_VOLUME_ID="" ;; esac
}

ensure_cloudwatch_alarms() {
  local mem_threshold=$((400 * 1024 * 1024))
  local ebs_threshold=$((2 * 1024 * 1024 * 1024))
  if [ "$MODE" = "dry-run" ]; then
    echo "would ensure CloudWatch alarms (no notification actions): mem_available<400MB for 2 minutes, swap_used_percent>80%, EBS VolumeReadBytes>2GB per 5 minutes${ROOT_VOLUME_ID:+ on volume ${ROOT_VOLUME_ID}}"
    return 0
  fi
  if [ -z "$INSTANCE_ID" ]; then
    echo "ERROR: no control-plane instance available for CloudWatch alarms" >&2
    exit 1
  fi
  if [ -z "$ROOT_VOLUME_ID" ]; then
    echo "ERROR: unable to resolve root volume id for EC2 instance ${INSTANCE_ID}" >&2
    exit 1
  fi
  aws_cli cloudwatch put-metric-alarm \
    --alarm-name "y-agent-control-plane-mem-available-low" \
    --alarm-description "Control-plane MemAvailable below 400MB for 2 minutes (todo 5232)" \
    --namespace "y-agent/ControlPlane" \
    --metric-name "mem_available" \
    --statistic "Average" \
    --period 60 \
    --threshold "$mem_threshold" \
    --comparison-operator "LessThanThreshold" \
    --evaluation-periods 2 \
    --datapoints-to-alarm 2 \
    --treat-missing-data "notBreaching" \
    --dimensions "Name=InstanceId,Value=${INSTANCE_ID}" >/dev/null
  aws_cli cloudwatch put-metric-alarm \
    --alarm-name "y-agent-control-plane-swap-high" \
    --alarm-description "Control-plane swap usage above 80% (todo 5232)" \
    --namespace "y-agent/ControlPlane" \
    --metric-name "swap_used_percent" \
    --statistic "Average" \
    --period 60 \
    --threshold 80 \
    --comparison-operator "GreaterThanThreshold" \
    --evaluation-periods 2 \
    --datapoints-to-alarm 2 \
    --treat-missing-data "notBreaching" \
    --dimensions "Name=InstanceId,Value=${INSTANCE_ID}" >/dev/null
  aws_cli cloudwatch put-metric-alarm \
    --alarm-name "y-agent-control-plane-ebs-read-burst" \
    --alarm-description "Control-plane root volume VolumeReadBytes above 2GB per 5 minutes (todo 5232)" \
    --namespace "AWS/EBS" \
    --metric-name "VolumeReadBytes" \
    --statistic "Sum" \
    --period 300 \
    --threshold "$ebs_threshold" \
    --comparison-operator "GreaterThanThreshold" \
    --evaluation-periods 1 \
    --datapoints-to-alarm 1 \
    --treat-missing-data "notBreaching" \
    --dimensions "Name=VolumeId,Value=${ROOT_VOLUME_ID}" >/dev/null
  echo "ensured CloudWatch alarms: mem-available-low, swap-high, ebs-read-burst (no notification actions)"
}

ensure_instance() {
  resolve_instance
  if [ -n "$INSTANCE_ID" ]; then
    echo "reuse EC2 instance ${INSTANCE_ID} (${INSTANCE_STATE})"
    local current_type
    current_type="$(aws_cli ec2 describe-instances \
      --instance-ids "$INSTANCE_ID" \
      --query 'Reservations[0].Instances[0].InstanceType' --output text | tr -d '\r')"
    if [ "$current_type" != "$INSTANCE_TYPE" ]; then
      if [ "$MODE" = "dry-run" ]; then
        echo "would resize EC2 instance ${INSTANCE_ID} from ${current_type} to ${INSTANCE_TYPE}: stop -> modify-instance-attribute -> start, wait status ok/2/2"
        return 0
      fi
      resize_instance "$current_type" || return 1
      resolve_instance
      INSTANCE_STATE="running"
      return 0
    fi
    if [ "$MODE" = "dry-run" ]; then
      return 0
    fi
    if [ "$INSTANCE_STATE" = "stopping" ]; then
      aws_cli ec2 wait instance-stopped --instance-ids "$INSTANCE_ID"
    fi
    if [ "$INSTANCE_STATE" != "running" ]; then
      aws_cli ec2 start-instances --instance-ids "$INSTANCE_ID" >/dev/null
      aws_cli ec2 wait instance-running --instance-ids "$INSTANCE_ID"
      echo "started EC2 instance ${INSTANCE_ID}"
    fi
  else
    if [ "$MODE" = "dry-run" ]; then
      echo "would launch ${INSTANCE_TYPE} ${INSTANCE_NAME} in ${SUBNET_ID} (AL2023 x86_64, no public IP, IMDSv2 required, ${ROOT_VOLUME_GB}GB gp3 encrypted, hibernation off)"
      return 0
    fi
    local ami_id
    ami_id="$(aws_cli ssm get-parameter \
      --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
      --query 'Parameter.Value' --output text)"
    if [ -z "$ami_id" ] || [ "$ami_id" = "None" ]; then
      echo "ERROR: unable to resolve latest AL2023 x86_64 AMI from SSM" >&2
      exit 1
    fi
    local run_attempt=0 run_error=""
    while :; do
      if INSTANCE_ID="$(aws_cli ec2 run-instances \
        --image-id "$ami_id" \
        --instance-type "$INSTANCE_TYPE" \
        --subnet-id "$SUBNET_ID" \
        --no-associate-public-ip-address \
        --security-group-ids "$SECURITY_GROUP_ID" \
        --iam-instance-profile "Name=${PROFILE_NAME}" \
        --key-name "$KEY_NAME" \
        --metadata-options "HttpTokens=required,HttpEndpoint=enabled" \
        --hibernation-options "Configured=false" \
        --block-device-mappings "[{\"DeviceName\":\"/dev/xvda\",\"Ebs\":{\"VolumeSize\":${ROOT_VOLUME_GB},\"VolumeType\":\"gp3\",\"Encrypted\":true,\"DeleteOnTermination\":true}}]" \
        --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=${INSTANCE_NAME}}]" \
        --query 'Instances[0].InstanceId' --output text 2>"${SSH_DIR}/.control-plane-run-instances.err")"; then
        rm -f "${SSH_DIR}/.control-plane-run-instances.err"
        break
      fi
      run_error="$(cat "${SSH_DIR}/.control-plane-run-instances.err")"
      run_attempt=$((run_attempt + 1))
      if [ "$run_attempt" -ge 10 ] || ! printf '%s' "$run_error" | grep -qi 'iamInstanceProfile'; then
        rm -f "${SSH_DIR}/.control-plane-run-instances.err"
        echo "ERROR: run-instances failed: ${run_error}" >&2
        exit 1
      fi
      sleep 2
    done
    aws_cli ec2 wait instance-running --instance-ids "$INSTANCE_ID"
    echo "launched EC2 instance ${INSTANCE_ID} (${INSTANCE_TYPE}, ami ${ami_id})"
  fi
  resolve_instance
  if [ -z "$INSTANCE_DNS" ] || [ "$INSTANCE_DNS" = "None" ] || [ "$INSTANCE_DNS" = "" ]; then
    INSTANCE_DNS="$(aws_cli ec2 describe-instances \
      --instance-ids "$INSTANCE_ID" \
      --query 'Reservations[0].Instances[0].PrivateDnsName' --output text)"
  fi
  if [ -z "$INSTANCE_DNS" ] || [ "$INSTANCE_DNS" = "None" ]; then
    echo "ERROR: instance ${INSTANCE_ID} has no PrivateDnsName" >&2
    exit 1
  fi
}

ssh_ec2_user() {
  ssh -i "$SSH_KEY_PATH" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 \
    -o StrictHostKeyChecking=accept-new "ec2-user@${INSTANCE_DNS}" "$@"
}

ssh_roy() {
  ssh -i "$SSH_KEY_PATH" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 \
    -o StrictHostKeyChecking=accept-new "roy@${INSTANCE_DNS}" "$@"
}

wait_for_ec2_ssh() {
  local attempt=0
  while [ "$attempt" -lt 60 ]; do
    if ssh_ec2_user true >/dev/null 2>&1; then
      return 0
    fi
    attempt=$((attempt + 1))
    sleep 3
  done
  echo "ERROR: SSH to ec2-user@${INSTANCE_DNS} did not become ready; instance ${INSTANCE_ID} kept for retry" >&2
  return 1
}

init_instance_users() {
  local pubkey
  pubkey="$(cat "${SSH_KEY_PATH}.pub")"
  wait_for_ec2_ssh
  ssh_ec2_user "sudo -n bash -s -- '${pubkey}'" <<'REMOTE'
set -euo pipefail
pubkey="$1"

if ! id -u roy >/dev/null 2>&1; then
  useradd -m -d /home/roy -s /bin/bash roy
fi

printf 'roy ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/roy.tmp
visudo -cf /etc/sudoers.d/roy.tmp >/dev/null
install -m 0440 -o root -g root /etc/sudoers.d/roy.tmp /etc/sudoers.d/roy
rm -f /etc/sudoers.d/roy.tmp

install -d -m 0700 -o roy -g roy /home/roy/.ssh
printf '%s\n' "$pubkey" > /home/roy/.ssh/authorized_keys
chown roy:roy /home/roy/.ssh/authorized_keys
chmod 0600 /home/roy/.ssh/authorized_keys

dnf install -y git rsync >/dev/null
if ! command -v curl >/dev/null 2>&1; then
  dnf install -y curl-minimal >/dev/null
fi

if [ ! -x /home/roy/.local/bin/uv ]; then
  runuser -u roy -- env HOME=/home/roy \
    PATH=/usr/local/bin:/usr/bin:/bin \
    bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
fi
ln -sf /home/roy/.local/bin/uv /usr/local/bin/uv

if [ -e /Users ]; then
  chmod go-w /Users
fi
runuser -u roy -- test ! -e /Users/roy/luohy15
runuser -u roy -- test ! -w /Users
echo "initialized roy: sudo, authorized_keys, uv, rsync, git, curl"
REMOTE
  echo "initialized service user ${SERVICE_USER} on ${INSTANCE_ID}"
}

verify_roy_ssh() {
  local attempt=0
  while [ "$attempt" -lt 20 ]; do
    if ssh_roy "sudo -n true && uv --version && rsync --version" >/dev/null 2>&1; then
      echo "verified roy ssh: sudo -n, uv, rsync"
      return 0
    fi
    attempt=$((attempt + 1))
    sleep 3
  done
  echo "ERROR: roy SSH verification failed on ${INSTANCE_DNS}; instance ${INSTANCE_ID} kept for retry" >&2
  return 1
}

set_env_key() {
  local file="$1" key="$2" value="$3" tmp_dir tmp_file
  tmp_dir="$(dirname "$file")"
  tmp_file="${tmp_dir}/.env.control-plane.$$.${key}"
  if [ -f "$file" ]; then
    awk -v k="$key" -v v="$value" '
      BEGIN { done = 0 }
      index($0, k "=") == 1 { print k "=" v; done = 1; next }
      { print }
      END { if (!done) print k "=" v }
    ' "$file" > "$tmp_file"
  else
    printf '%s=%s\n' "$key" "$value" > "$tmp_file"
  fi
  chmod 600 "$tmp_file"
  mv "$tmp_file" "$file"
}

write_env_file() {
  local env_dir
  env_dir="$(dirname "$ENV_FILE")"
  install -d -m 0755 "$env_dir"
  if [ ! -f "$ENV_FILE" ]; then
    (umask 077 && : > "$ENV_FILE")
  fi
  set_env_key "$ENV_FILE" "CONTROL_PLANE_INSTANCE_ID" "$INSTANCE_ID"
  set_env_key "$ENV_FILE" "CONTROL_PLANE_ORIGIN_DOMAIN" "$INSTANCE_DNS"
  set_env_key "$ENV_FILE" "CONTROL_PLANE_SECURITY_GROUP_ID" "$SECURITY_GROUP_ID"
  set_env_key "$ENV_FILE" "CONTROL_PLANE_HOST" "$INSTANCE_DNS"
  set_env_key "$ENV_FILE" "CONTROL_PLANE_USER" "$SERVICE_USER"
  set_env_key "$ENV_FILE" "CONTROL_PLANE_SSH_KEY" "$SSH_KEY_PATH"
  set_env_key "$ENV_FILE" "CONTROL_PLANE_PORT" "22"
  chmod 600 "$ENV_FILE"
  echo "wrote ${ENV_FILE}: CONTROL_PLANE_INSTANCE_ID=${INSTANCE_ID} CONTROL_PLANE_ORIGIN_DOMAIN=${INSTANCE_DNS} CONTROL_PLANE_SECURITY_GROUP_ID=${SECURITY_GROUP_ID}"
}

print_dry_run_header() {
  echo "dry-run precheck for stack ${STACK} in ${AWS_REGION} (account ${ACCOUNT_ID}):"
  echo "  policy resources: jobs=${JOB_QUEUE_ARN} table=${CACHE_TABLE_ARN}"
  echo "  buckets: ${Y_AGENT_S3_BUCKET:-none}"
  if [ -n "$TENANT_MASTER_KEY_PARAMETER" ]; then
    echo "  tenant master key parameter: ${TENANT_MASTER_KEY_PARAMETER}"
  fi
  if [ -f "$ENV_FILE" ] && grep -q '^CONTROL_PLANE_INSTANCE_ID=' "$ENV_FILE"; then
    echo "  existing .env CONTROL_PLANE_* present in ${ENV_FILE}"
  else
    echo "  .env CONTROL_PLANE_* not yet written to ${ENV_FILE}"
  fi
}

main() {
  require_tools
  load_stack_context
  ROLE_POLICY_JSON="$(build_role_policy)"
  INSTANCE_ID=""
  INSTANCE_STATE=""
  INSTANCE_DNS=""
  SECURITY_GROUP_ID="$(find_security_group)"
  case "$SECURITY_GROUP_ID" in None) SECURITY_GROUP_ID="" ;; esac

  if [ "$MODE" = "update-env" ]; then
    resolve_instance
    if [ -z "$INSTANCE_ID" ]; then
      echo "ERROR: no ${INSTANCE_NAME} instance found; run scripts/control-plane-bootstrap.sh first" >&2
      exit 1
    fi
    if [ -z "$SECURITY_GROUP_ID" ]; then
      echo "ERROR: security group ${SG_NAME} not found; run scripts/control-plane-bootstrap.sh first" >&2
      exit 1
    fi
    if [ -z "$INSTANCE_DNS" ] || [ "$INSTANCE_DNS" = "None" ]; then
      INSTANCE_DNS="$(aws_cli ec2 describe-instances \
        --instance-ids "$INSTANCE_ID" \
        --query 'Reservations[0].Instances[0].PrivateDnsName' --output text)"
    fi
    if [ -z "$INSTANCE_DNS" ] || [ "$INSTANCE_DNS" = "None" ]; then
      echo "ERROR: instance ${INSTANCE_ID} has no PrivateDnsName" >&2
      exit 1
    fi
    write_env_file
    exit 0
  fi

  if [ "$MODE" = "dry-run" ]; then
    print_dry_run_header
    ensure_ssh_key
    ensure_key_pair
    ensure_role
    ensure_instance_profile
    ensure_security_group
    ensure_instance
    resolve_instance
    resolve_root_volume
    ensure_cloudwatch_alarms
    echo "dry-run complete: no AWS resources were modified"
    exit 0
  fi

  ensure_ssh_key
  ensure_key_pair
  ensure_role
  ensure_instance_profile
  ensure_security_group
  ensure_instance
  resolve_instance
  resolve_root_volume
  ensure_cloudwatch_alarms
  init_instance_users
  verify_roy_ssh
  write_env_file
}

main
