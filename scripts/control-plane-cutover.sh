#!/usr/bin/env bash
# Control-plane EC2 cutover helper (todo 5093).
# Generates /etc/y-agent/control-plane.env from the three Lambda environments
# and disables/re-enables Lambda SQS ESM + EventBridge schedules for rollback.
#
# Cutover order:
#   control-plane-bootstrap.sh -> control-plane-cutover.sh write-env ->
#   control-plane-cutover.sh disable-triggers ->
#   deploy-control-plane.sh --initial-install ->
#   manual infra deploy of the template (switches CloudFront /api/* to ControlPlaneOrigin)
#
# Rollback order:
#   control-plane-cutover.sh enable-triggers (stops control-plane worker/scheduler first) ->
#   restore CloudFront APIOrigin (redeploy prior template revision or equivalent manual origin update)
#
# Usage:
#   scripts/control-plane-cutover.sh [target options] write-env
#   scripts/control-plane-cutover.sh [target options] disable-triggers
#   scripts/control-plane-cutover.sh [target options] enable-triggers
#   scripts/control-plane-cutover.sh [target options] cutover   # write-env + disable-triggers
#
# Target options: --ssh ALIAS | (--host HOST [--user USER] [--key PATH] [--port PORT])
# Defaults come from the repo .env CONTROL_PLANE_* values written by
# scripts/control-plane-bootstrap.sh; explicit target flags override them.

set -euo pipefail

STACK="${STACK_NAME:-y-agent}"
AWS_REGION="${AWS_REGION:-us-east-1}"
ENV_DIR="/etc/y-agent"
ENV_PATH="${ENV_DIR}/control-plane.env"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
ENV_FILE="${CONTROL_PLANE_ENV_FILE:-${ROOT}/.env}"
SSH_ALIAS=""
TARGET_HOST=""
TARGET_USER=""
SSH_KEY=""
SSH_PORT=""
PORT_SET=0
SSH_OPTS=()
SSH_TARGET=""

usage() {
  cat >&2 <<'EOF'
Usage: scripts/control-plane-cutover.sh [target options] <write-env|disable-triggers|enable-triggers|cutover>
Target options (defaults read from repo .env CONTROL_PLANE_* when omitted):
  --ssh ALIAS       use an ssh config alias
  --host HOST       control-plane host or user@host
  --user USER       ssh user for --host (default: roy)
  --key PATH        ssh private key for --host
  --port PORT       ssh port for --host (default: 22)
  --stack NAME      CloudFormation stack name (default: y-agent)
  --region REGION   AWS region (default: us-east-1)
Cutover order:
  control-plane-bootstrap.sh -> write-env -> disable-triggers ->
  deploy-control-plane.sh --initial-install -> manual infra deploy (CloudFront switch)
EOF
  exit 1
}

env_get() {
  local key="$1" value=""
  [ -f "$ENV_FILE" ] || return 0
  value="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)"
  value="${value%$'\r'}"
  if { [[ "$value" == \"*\" ]] && [[ "$value" == *\" ]]; } || { [[ "$value" == \'*\' ]] && [[ "$value" == *\' ]]; }; then
    value="${value:1:${#value}-2}"
  fi
  printf '%s' "$value"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ssh) [ $# -ge 2 ] || usage; SSH_ALIAS="$2"; shift 2 ;;
    --host) [ $# -ge 2 ] || usage; TARGET_HOST="$2"; shift 2 ;;
    --user) [ $# -ge 2 ] || usage; TARGET_USER="$2"; shift 2 ;;
    --key) [ $# -ge 2 ] || usage; SSH_KEY="$2"; shift 2 ;;
    --port) [ $# -ge 2 ] || usage; SSH_PORT="$2"; PORT_SET=1; shift 2 ;;
    --stack) [ $# -ge 2 ] || usage; STACK="$2"; shift 2 ;;
    --region) [ $# -ge 2 ] || usage; AWS_REGION="$2"; shift 2 ;;
    -h|--help) usage ;;
    write-env|disable-triggers|enable-triggers|cutover)
      [ $# -eq 1 ] || usage
      COMMAND="$1"
      shift
      ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage ;;
  esac
done
COMMAND="${COMMAND:-}"
[ -n "$COMMAND" ] || usage

if [ -n "$SSH_ALIAS" ] && [ -n "$TARGET_HOST" ]; then
  echo "ERROR: use either --ssh or --host, not both" >&2
  exit 1
fi
if [ -z "$SSH_ALIAS" ]; then
  if [ -z "$TARGET_HOST" ]; then
    TARGET_HOST="$(env_get CONTROL_PLANE_HOST)"
  fi
  if [ -z "$TARGET_HOST" ]; then
    TARGET_HOST="$(env_get CONTROL_PLANE_ORIGIN_DOMAIN)"
  fi
  if [ -z "$TARGET_USER" ]; then
    TARGET_USER="$(env_get CONTROL_PLANE_USER)"
  fi
  if [ -z "$SSH_KEY" ]; then
    SSH_KEY="$(env_get CONTROL_PLANE_SSH_KEY)"
  fi
  if [ -z "$SSH_PORT" ]; then
    SSH_PORT="$(env_get CONTROL_PLANE_PORT)"
  fi
fi
TARGET_USER="${TARGET_USER:-roy}"
SSH_PORT="${SSH_PORT:-22}"

configure_ssh() {
  [ -n "$SSH_TARGET" ] && return 0
  if [ -n "$SSH_ALIAS" ]; then
    SSH_TARGET="$SSH_ALIAS"
  elif [ -n "$TARGET_HOST" ]; then
    if [[ "$TARGET_HOST" == *@* ]]; then
      SSH_TARGET="$TARGET_HOST"
    else
      SSH_TARGET="${TARGET_USER}@${TARGET_HOST}"
    fi
  else
    echo "ERROR: --ssh/--host or CONTROL_PLANE_HOST/CONTROL_PLANE_ORIGIN_DOMAIN in ${ENV_FILE} is required for ${COMMAND}" >&2
    exit 1
  fi
  SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
  if [ -n "$SSH_KEY" ]; then
    SSH_OPTS+=(-i "$SSH_KEY" -o IdentitiesOnly=yes)
  fi
  if [ "$PORT_SET" -eq 1 ] || [ -z "$SSH_ALIAS" ]; then
    SSH_OPTS+=(-p "$SSH_PORT")
  fi
}

ssh_run() {
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}

aws_cli() {
  aws --region "$AWS_REGION" --no-cli-pager "$@"
}

fetch_lambda_env() {
  local function_name="$1"
  aws_cli lambda get-function-configuration \
    --function-name "$function_name" \
    --query 'Configuration.Environment.Variables // {}' \
    --output json
}

write_env() {
  configure_ssh
  command -v jq >/dev/null 2>&1 || {
    echo "ERROR: jq is required to generate ${ENV_PATH}" >&2
    exit 1
  }
  local api_json worker_json admin_json idle_value env_lines key_count
  api_json="$(fetch_lambda_env "${STACK}-api")"
  worker_json="$(fetch_lambda_env "${STACK}-worker")"
  admin_json="$(fetch_lambda_env "${STACK}-admin")"
  idle_value="$(aws_cli cloudformation describe-stacks \
    --stack-name "$STACK" \
    --query "Stacks[0].Parameters[?ParameterKey=='IdleStopNodesEnabled'].ParameterValue | [0]" \
    --output text 2>/dev/null || true)"
  case "$idle_value" in
    ENABLED|DISABLED) ;;
    *) idle_value="ENABLED" ;;
  esac

  env_lines="$(jq -s -r \
    --arg region "$AWS_REGION" \
    --arg api_url "http://127.0.0.1:8080" \
    --arg home "/Users/roy/luohy15" \
    --arg idle "$idle_value" '
      (.[0] // {}) + (.[1] // {}) + (.[2] // {})
      | del(
          .PORT,
          .AWS_LAMBDA_EXEC_WRAPPER,
          .AWS_LWA_INVOKE_MODE,
          .AWS_LAMBDA_FUNCTION_NAME,
          .AWS_LAMBDA_LOG_GROUP_NAME,
          .AWS_LAMBDA_LOG_STREAM_NAME,
          ._HANDLER,
          .AWS_LAMBDA_RUNTIME_API
        )
      | .AWS_REGION = $region
      | .Y_AGENT_API_URL = $api_url
      | .Y_AGENT_HOME = $home
      | .IDLE_STOP_NODES_ENABLED = $idle
      | to_entries
      | sort_by(.key)[]
      | "\(.key)=\(.value | @json)"
    ' \
    <(printf '%s\n' "$api_json") \
    <(printf '%s\n' "$worker_json") \
    <(printf '%s\n' "$admin_json"))"
  key_count="$(printf '%s\n' "$env_lines" | wc -l | tr -d ' ')"

  printf '%s\n' "$env_lines" | ssh_run \
    "sudo -n install -d -m 0755 -o root -g root '${ENV_DIR}' && \
     sudo -n tee '${ENV_PATH}' >/dev/null && \
     sudo -n chown root:root '${ENV_PATH}' && \
     sudo -n chmod 0600 '${ENV_PATH}'"
  echo "wrote ${ENV_PATH} keys=${key_count} idle_stop_nodes=${idle_value}"
}

toggle_triggers() {
  local desired="$1" worker_function uuid row logical rule enabled idle_enabled
  worker_function="${STACK}-worker"
  command -v jq >/dev/null 2>&1 || {
    echo "ERROR: jq is required to toggle Lambda triggers" >&2
    exit 1
  }
  idle_enabled="$(aws_cli cloudformation describe-stacks \
    --stack-name "$STACK" \
    --query "Stacks[0].Parameters[?ParameterKey=='IdleStopNodesEnabled'].ParameterValue | [0]" \
    --output text 2>/dev/null || true)"
  case "$idle_enabled" in
    DISABLED) ;;
    *) idle_enabled="ENABLED" ;;
  esac

  mapfile -t mappings < <(
    aws_cli lambda list-event-source-mappings \
      --function-name "$worker_function" \
      --query 'EventSourceMappings[].UUID' \
      --output text | tr '\t' '\n' | sed '/^$/d'
  )
  for uuid in "${mappings[@]}"; do
    if [ "$desired" = "disable" ]; then enabled="false"; else enabled="true"; fi
    aws_cli lambda update-event-source-mapping \
      --uuid "$uuid" \
      --function-name "$worker_function" \
      --enabled "$enabled" >/dev/null
    echo "${desired} esm ${uuid}"
  done

  mapfile -t rule_rows < <(
    aws_cli cloudformation list-stack-resources \
      --stack-name "$STACK" \
      --query "StackResourceSummaries[?ResourceType=='AWS::Events::Rule'].[LogicalResourceId,PhysicalResourceId]" \
      --output json | jq -r '.[] | @tsv' | sed '/^$/d'
  )
  for row in "${rule_rows[@]}"; do
    IFS=$'\t' read -r logical rule <<< "$row"
    if [ "$desired" = "enable" ] && [[ "$logical" == *IdleStopNodesSchedule* ]] && [ "$idle_enabled" = "DISABLED" ]; then
      aws_cli events disable-rule --name "$rule" >/dev/null
      echo "keep-disabled rule ${rule} (IdleStopNodesSchedule DISABLED)"
      continue
    fi
    if [ "$desired" = "disable" ]; then
      aws_cli events disable-rule --name "$rule" >/dev/null
    else
      aws_cli events enable-rule --name "$rule" >/dev/null
    fi
    echo "${desired} rule ${rule}"
  done
}

stop_control_plane_consumers() {
  configure_ssh
  ssh_run "bash -s" <<'REMOTE'
set -euo pipefail
for unit in y-agent-worker y-agent-scheduler; do
  if sudo -n systemctl cat "$unit.service" >/dev/null 2>&1; then
    sudo -n systemctl stop "$unit.service"
  fi
done
for unit in y-agent-worker y-agent-scheduler; do
  if sudo -n systemctl is-active --quiet "$unit.service" 2>/dev/null; then
    echo "ERROR: ${unit}.service is still active; refusing to re-enable Lambda triggers" >&2
    exit 1
  fi
done
echo "stopped control plane consumers: y-agent-worker.service y-agent-scheduler.service"
REMOTE
}

case "$COMMAND" in
  write-env)
    write_env
    ;;
  disable-triggers)
    toggle_triggers disable
    ;;
  enable-triggers)
    stop_control_plane_consumers
    toggle_triggers enable
    ;;
  cutover)
    write_env
    toggle_triggers disable
    ;;
esac
