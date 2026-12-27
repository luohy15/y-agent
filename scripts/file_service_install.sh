#!/usr/bin/env bash
# Install/refresh the EC2-local y-agent file service (todo 5087).
# Usage: sudo scripts/file_service_install.sh install

set -euo pipefail

SERVICE_NAME="y-agent-file-service"
# Each default EC2 node serves only its own workspace; override these when a
# tenant node uses a different account. (todo 5115)
SERVICE_USER="${FILE_SERVICE_USER:-roy}"
SERVICE_GROUP="${FILE_SERVICE_GROUP:-roy}"
ENV_DIR="/etc/y-agent"
ENV_FILE="${ENV_DIR}/file-service.env"
UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"
SLEEP_HOOK_PATH="/usr/lib/systemd/system-sleep/${SERVICE_NAME}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
UNIT_SRC="${REPO_DIR}/scripts/${SERVICE_NAME}.service"
SLEEP_HOOK_SRC="${REPO_DIR}/scripts/${SERVICE_NAME}-sleep-hook.sh"
VENV_PYTHON="${REPO_DIR}/.venv/bin/python"
DEFAULT_MAINTAINER_USER_ID="4e3938bd4da22878a12f094f18ffa543_luohycs_at_gmail_dot_com"

usage() {
  echo "Usage: sudo $0 install" >&2
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: must run as root (use sudo)" >&2
    exit 1
  fi
}

read_env_value() {
  local key="$1"
  local file="$2"
  local line value
  line=$(grep -E "^[[:space:]]*${key}=" "$file" | tail -n 1 || true)
  if [ -z "$line" ]; then
    printf ''
    return 0
  fi
  value="${line#*=}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  if [[ ${#value} -ge 2 && "${value:0:1}" == '"' && "${value: -1}" == '"' ]]; then
    value="${value:1:${#value}-2}"
  fi
  if [[ ${#value} -ge 2 && "${value:0:1}" == "'" && "${value: -1}" == "'" ]]; then
    value="${value:1:${#value}-2}"
  fi
  printf '%s' "$value"
}

env_quote() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  printf '"%s"' "$value"
}

instance_id() {
  local token id
  token=$(curl -fsS --max-time 2 -X PUT "http://169.254.169.254/latest/api/token" \
    -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true)
  if [ -n "$token" ]; then
    id=$(curl -fsS --max-time 2 -H "X-aws-ec2-metadata-token: ${token}" \
      http://169.254.169.254/latest/meta-data/instance-id 2>/dev/null || true)
  else
    id=$(curl -fsS --max-time 2 http://169.254.169.254/latest/meta-data/instance-id 2>/dev/null || true)
  fi
  printf '%s' "$id"
}

write_env_file() {
  local env_src="${REPO_DIR}/.env"
  local database_url jwt_secret maintainer_id y_agent_home y_agent_timezone local_instance tmp
  local photo_store_dir photo_signing_secret signing_secret data_mode
  [ -f "$env_src" ] || {
    echo "ERROR: missing ${env_src}" >&2
    exit 1
  }
  database_url="$(read_env_value DATABASE_URL "$env_src")"
  jwt_secret="$(read_env_value JWT_SECRET_KEY "$env_src")"
  maintainer_id="$(read_env_value Y_AGENT_MODULE_MAINTAINER_USER_ID "$env_src")"
  y_agent_home="$(read_env_value Y_AGENT_HOME "$env_src")"
  y_agent_timezone="$(read_env_value Y_AGENT_TIMEZONE "$env_src")"
  photo_store_dir="$(read_env_value Y_AGENT_PHOTO_STORE_DIR "$env_src")"
  photo_signing_secret="$(read_env_value Y_AGENT_PHOTO_SIGNING_SECRET "$env_src")"
  signing_secret="${FILE_SERVICE_SIGNING_SECRET:-$(read_env_value Y_AGENT_FILE_SERVICE_SIGNING_SECRET "$env_src")}"
  data_mode="${FILE_SERVICE_DATA_MODE:-}"
  local_instance="$(instance_id)"

  if [ -z "$data_mode" ]; then
    if [ -n "$database_url" ] && [ -n "$jwt_secret" ]; then
      data_mode="database"
    else
      data_mode="signed"
    fi
  fi
  if [ "$data_mode" != "signed" ] && [ "$data_mode" != "database" ]; then
    echo "ERROR: FILE_SERVICE_DATA_MODE must be signed or database" >&2
    exit 1
  fi
  if [ "$data_mode" = "database" ] && { [ -z "$database_url" ] || [ -z "$jwt_secret" ]; }; then
    echo "ERROR: database mode requires DATABASE_URL and JWT_SECRET_KEY in ${env_src}" >&2
    exit 1
  fi
  if [ "$data_mode" = "signed" ] && [ -z "$signing_secret" ]; then
    echo "ERROR: signed mode requires FILE_SERVICE_SIGNING_SECRET or Y_AGENT_FILE_SERVICE_SIGNING_SECRET" >&2
    exit 1
  fi
  if [ -z "$local_instance" ]; then
    echo "ERROR: could not resolve the EC2 instance id from IMDS" >&2
    exit 1
  fi
  maintainer_id="${maintainer_id:-$DEFAULT_MAINTAINER_USER_ID}"
  y_agent_home="${y_agent_home:-/Users/roy/luohy15}"
  y_agent_timezone="${y_agent_timezone:-Asia/Shanghai}"
  photo_store_dir="${photo_store_dir:-${y_agent_home}/assets/photo-store}"
  if [ ! -d "$y_agent_home" ]; then
    echo "ERROR: Y_AGENT_HOME directory ${y_agent_home} does not exist on this node" >&2
    exit 1
  fi

  install -d -m 0755 -o root -g root "$ENV_DIR"
  tmp="$(mktemp "${ENV_DIR}/.file-service.env.XXXXXX")"
  {
    echo "Y_AGENT_FILE_SERVICE_DATA_MODE=$(env_quote "$data_mode")"
    echo "Y_AGENT_FILE_SERVICE_INSTANCE_ID=$(env_quote "$local_instance")"
    echo "Y_AGENT_HOME=$(env_quote "$y_agent_home")"
    echo "Y_AGENT_TIMEZONE=$(env_quote "$y_agent_timezone")"
    echo "Y_AGENT_PHOTO_STORE_DIR=$(env_quote "$photo_store_dir")"
    if [ -n "$signing_secret" ]; then
      echo "Y_AGENT_FILE_SERVICE_SIGNING_SECRET=$(env_quote "$signing_secret")"
    fi
    if [ "$data_mode" = "database" ]; then
      echo "DATABASE_URL=$(env_quote "$database_url")"
      echo "JWT_SECRET_KEY=$(env_quote "$jwt_secret")"
      echo "Y_AGENT_MODULE_MAINTAINER_USER_ID=$(env_quote "$maintainer_id")"
      if [ -n "$photo_signing_secret" ]; then
        echo "Y_AGENT_PHOTO_SIGNING_SECRET=$(env_quote "$photo_signing_secret")"
      fi
    fi
  } > "$tmp"
  chown root:root "$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$ENV_FILE"
}

install_unit() {
  [ -f "$UNIT_SRC" ] || {
    echo "ERROR: missing unit template ${UNIT_SRC}" >&2
    exit 1
  }
  local tmp
  tmp="$(mktemp "${UNIT_PATH}.XXXXXX")"
  sed \
    -e "s|@REPO_DIR@|${REPO_DIR}|g" \
    -e "s|@SERVICE_USER@|${SERVICE_USER}|g" \
    -e "s|@SERVICE_GROUP@|${SERVICE_GROUP}|g" \
    "$UNIT_SRC" > "$tmp"
  chown root:root "$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$UNIT_PATH"
}

install_sleep_hook() {
  [ -f "$SLEEP_HOOK_SRC" ] || {
    echo "ERROR: missing sleep hook ${SLEEP_HOOK_SRC}" >&2
    exit 1
  }
  install -d -m 0755 -o root -g root /usr/lib/systemd/system-sleep
  local tmp
  tmp="$(mktemp "${SLEEP_HOOK_PATH}.XXXXXX")"
  cp "$SLEEP_HOOK_SRC" "$tmp"
  chown root:root "$tmp"
  chmod 0755 "$tmp"
  mv -f "$tmp" "$SLEEP_HOOK_PATH"
}

wait_for_health() {
  local attempt
  for attempt in $(seq 1 30); do
    if curl -fsS --max-time 2 http://127.0.0.1:8080/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

cmd="${1:-}"
case "$cmd" in
  install) ;;
  *)
    usage
    exit 1
    ;;
esac

require_root
id "$SERVICE_USER" >/dev/null 2>&1 || {
  echo "ERROR: service user ${SERVICE_USER} does not exist" >&2
  exit 1
}
getent group "$SERVICE_GROUP" >/dev/null 2>&1 || {
  echo "ERROR: service group ${SERVICE_GROUP} does not exist" >&2
  exit 1
}
[ -x "$VENV_PYTHON" ] || {
  echo "ERROR: missing worktree venv python ${VENV_PYTHON}; run uv sync --locked first" >&2
  exit 1
}
[ -f "$REPO_DIR/scripts/y-agent-file-service.service" ] || {
  echo "ERROR: missing ${UNIT_SRC}" >&2
  exit 1
}

write_env_file
install_unit
install_sleep_hook
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service" >/dev/null
systemctl restart "${SERVICE_NAME}.service"

if wait_for_health; then
  echo "${SERVICE_NAME} installed and healthy on 127.0.0.1:8080"
else
  echo "ERROR: ${SERVICE_NAME} did not answer /health" >&2
  systemctl --no-pager status "${SERVICE_NAME}.service" >&2 || true
  journalctl -u "${SERVICE_NAME}.service" -n 50 --no-pager >&2 || true
  exit 1
fi
