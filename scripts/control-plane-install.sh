#!/usr/bin/env bash
# Install/refresh the persistent y-agent control plane on EC2 (todo 5093).
# Usage: sudo scripts/control-plane-install.sh install

set -euo pipefail

SERVICE_USER="roy"
SERVICE_GROUP="roy"
APP_DIR="/opt/y-agent/app"
SNAPSHOT_DIR="/opt/y-agent/snapshots"
ENV_DIR="/etc/y-agent"
ENV_FILE="${ENV_DIR}/control-plane.env"
UNITS=(y-agent-api y-agent-worker y-agent-scheduler)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
SOURCE_PATHS=(api worker admin storage agent cli scripts pyproject.toml uv.lock)

usage() {
  echo "Usage: sudo $0 install" >&2
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: must run as root (use sudo)" >&2
    exit 1
  fi
}

find_uv() {
  if [ -n "${UV_BIN:-}" ]; then
    printf '%s' "${UV_BIN}"
    return 0
  fi
  local service_home="$1" candidate root_uv=""
  if command -v uv >/dev/null 2>&1; then
    root_uv="$(command -v uv)"
  fi
  for candidate in "${service_home}/.local/bin/uv" /usr/local/bin/uv /usr/bin/uv "$root_uv"; do
    [ -n "$candidate" ] || continue
    if runuser -u "$SERVICE_USER" -- test -x "$candidate" 2>/dev/null; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}

source_checkout() {
  if [ "$REPO_DIR" = "$APP_DIR" ]; then
    return 0
  fi
  command -v rsync >/dev/null 2>&1 || {
    echo "ERROR: rsync is required to install source into ${APP_DIR}" >&2
    exit 1
  }
  rsync -a --delete \
    --exclude=.venv \
    --exclude=.git \
    --exclude=.env \
    --exclude=web \
    --exclude=node_modules \
    --exclude=.cache \
    --exclude=__pycache__ \
    --exclude='*.pyc' \
    --exclude=REVISION \
    --exclude=REVISION_PREVIOUS \
    -- "${SOURCE_PATHS[@]/#/${REPO_DIR}/}" "${APP_DIR}/"
}

wait_for_health() {
  local attempt
  for attempt in $(seq 1 30); do
    if curl -fsS --max-time 2 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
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

if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  echo "ERROR: service user ${SERVICE_USER} does not exist" >&2
  exit 1
fi
SERVICE_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
SERVICE_HOME="${SERVICE_HOME:-/home/${SERVICE_USER}}"

[ -f "$ENV_FILE" ] || {
  echo "ERROR: missing ${ENV_FILE}; restore it from /Users/roy/luohy15/backups/5098-control-plane.env (root-owned mode 0600) first" >&2
  exit 1
}
if [ -e /Users/roy/luohy15 ]; then
  echo "ERROR: /Users/roy/luohy15 exists on the control plane; the service user must not have a local workspace copy" >&2
  exit 1
fi
if runuser -u "$SERVICE_USER" -- test -w /Users 2>/dev/null; then
  echo "ERROR: service user ${SERVICE_USER} must not be able to write /Users" >&2
  exit 1
fi

install -d -m 0755 -o root -g root /opt/y-agent
install -d -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$APP_DIR" "$SNAPSHOT_DIR"
source_checkout
chown -R "$SERVICE_USER:$SERVICE_GROUP" "$APP_DIR"

UV_BIN="$(find_uv "$SERVICE_HOME")" || {
  echo "ERROR: uv not found; install uv for ${SERVICE_USER} or set UV_BIN" >&2
  exit 1
}
run_as_service_user() {
  runuser -u "$SERVICE_USER" -- env \
    HOME="$SERVICE_HOME" \
    PATH="${SERVICE_HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin" \
    "$@"
}
if [ ! -x "${APP_DIR}/.venv/bin/python" ]; then
  (cd "$APP_DIR" && run_as_service_user "$UV_BIN" venv --python 3.13 .venv)
fi
(cd "$APP_DIR" && run_as_service_user "$UV_BIN" sync --locked)
chown -R "$SERVICE_USER:$SERVICE_GROUP" "$APP_DIR/.venv"

for unit in "${UNITS[@]}"; do
  unit_src="${SCRIPT_DIR}/${unit}.service"
  [ -f "$unit_src" ] || {
    echo "ERROR: missing unit template ${unit_src}" >&2
    exit 1
  }
  install -m 0644 -o root -g root "$unit_src" "/etc/systemd/system/${unit}.service"
done

systemctl daemon-reload
for unit in "${UNITS[@]}"; do
  systemctl enable "${unit}.service" >/dev/null
done
systemctl restart "${UNITS[@]/%/.service}"

if ! wait_for_health; then
  echo "ERROR: control plane API did not answer /api/health" >&2
  systemctl --no-pager status "${UNITS[@]/%/.service}" >&2 || true
  journalctl -u y-agent-api -n 80 --no-pager >&2 || true
  exit 1
fi
for unit in "${UNITS[@]}"; do
  if ! systemctl is-active --quiet "${unit}.service"; then
    echo "ERROR: ${unit}.service is not active" >&2
    systemctl --no-pager status "${unit}.service" >&2 || true
    journalctl -u "${unit}.service" -n 80 --no-pager >&2 || true
    exit 1
  fi
done

echo "control plane installed: ${UNITS[*]} active, health ok on 127.0.0.1:8080"
