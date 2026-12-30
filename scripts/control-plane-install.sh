#!/usr/bin/env bash
# Install/refresh the persistent y-agent control plane on EC2 (todo 5093, 5105).
# Creates the blue/green slots, nginx 8080 proxy/static site directory, and slot-scoped systemd units.
# Usage: sudo scripts/control-plane-install.sh install
#        sudo scripts/control-plane-install.sh host-config  (2GB swap, sysctl tuning, CloudWatch agent)

set -euo pipefail

SERVICE_USER="roy"
SERVICE_GROUP="roy"
STATE_DIR="/opt/y-agent"
SLOT_ROOT="${STATE_DIR}/slots"
APP_DIR="${STATE_DIR}/app"
WEB_ROOT="${STATE_DIR}/web"
WEB_ASSETS="${WEB_ROOT}/assets"
WEB_RELEASES="${WEB_ROOT}/releases"
CURRENT_LINK="${STATE_DIR}/current"
ENV_DIR="/etc/y-agent"
ENV_FILE="${ENV_DIR}/control-plane.env"
NGINX_CONF="/etc/nginx/conf.d/y-agent-api.conf"
NGINX_UPSTREAM="/etc/nginx/y-agent-api-upstream.conf"
UNITS=(y-agent-api@.service y-agent-worker@.service y-agent-monitor@.service y-agent-scheduler.service y-agent-file-relay.service y-agent-host-metrics.service y-agent-host-metrics.timer)
SLOTS=(blue green)
LEGACY_UNITS=(y-agent-api.service y-agent-worker.service)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
SOURCE_PATHS=(api worker admin storage agent cli scripts pyproject.toml uv.lock)

usage() {
  echo "Usage: sudo $0 install|host-config" >&2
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

run_as_service_user() {
  runuser -u "$SERVICE_USER" -- env \
    HOME="$SERVICE_HOME" \
    PATH="${SERVICE_HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin" \
    "$@"
}

slot_port() {
  case "$1" in
    blue) printf '%s' 8081 ;;
    green) printf '%s' 8082 ;;
    *) return 1 ;;
  esac
}

slot_dir() {
  printf '%s/%s' "$SLOT_ROOT" "$1"
}

write_roy_file() {
  local path="$1" content="$2" tmp
  tmp="$(mktemp)"
  printf '%s\n' "$content" > "$tmp"
  install -m 0644 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$tmp" "$path"
  rm -f "$tmp"
}

write_port_env() {
  local slot="$1"
  local port="$2"
  local path="${ENV_DIR}/api-${slot}.env"
  printf 'API_PORT=%s\n' "$port" > "${ENV_DIR}/.api-${slot}.env.tmp"
  chmod 0644 "${ENV_DIR}/.api-${slot}.env.tmp"
  mv "${ENV_DIR}/.api-${slot}.env.tmp" "$path"
}

write_upstream() {
  local slot="$1" port="$2" tmp
  tmp="$(mktemp)"
  cat > "$tmp" <<EOF
# Managed by scripts/control-plane-install.sh / deploy-control-plane.sh.
# Points 8080 at the active y-agent API slot.
upstream y-agent_api {
    server 127.0.0.1:${port};
    keepalive 32;
}
EOF
  install -m 0644 -o root -g root "$tmp" "$NGINX_UPSTREAM"
  rm -f "$tmp"
}

install_source_to_slot() {
  local slot="$1" dst="$2"
  if [ "$REPO_DIR" = "$dst" ]; then
    return 0
  fi
  command -v rsync >/dev/null 2>&1 || {
    echo "ERROR: rsync is required to install source into ${dst}" >&2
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
    -- "${SOURCE_PATHS[@]/#/${REPO_DIR}/}" "${dst}/"
  chown -R "$SERVICE_USER:$SERVICE_GROUP" "$dst"
  echo "populated slot ${slot} from ${REPO_DIR}"
}

uv_sync_slot() {
  local slot="$1" dir="$2"
  if [ ! -x "${dir}/.venv/bin/python" ]; then
    (cd "$dir" && run_as_service_user "$UV_BIN" venv --python 3.13 .venv)
  fi
  (cd "$dir" && run_as_service_user "$UV_BIN" sync --locked)
  chown -R "$SERVICE_USER:$SERVICE_GROUP" "${dir}/.venv"
}

install_units() {
  for unit in "${UNITS[@]}"; do
    unit_src="${SCRIPT_DIR}/${unit}"
    [ -f "$unit_src" ] || {
      echo "ERROR: missing unit template ${unit_src}" >&2
      exit 1
    }
    install -m 0644 -o root -g root "$unit_src" "/etc/systemd/system/${unit}"
  done
  systemctl daemon-reload
}

wait_for_marker() {
  local path="$1"
  local timeout="${2:-15}"
  local deadline=$((SECONDS + timeout))
  while [ "$SECONDS" -lt "$deadline" ]; do
    [ -f "$path" ] && return 0
    sleep 0.1
  done
  return 1
}

wait_for_health() {
  local attempt
  for attempt in $(seq 1 60); do
    if curl -fsS --max-time 2 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  return 1
}

wait_for_relay_health() {
  local attempt
  for attempt in $(seq 1 60); do
    if curl -fsS --max-time 2 http://127.0.0.1:8090/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  return 1
}

activate_monitor() {
  local slot="$1"
  systemctl start "y-agent-monitor@${slot}.service" || return 1
  wait_for_marker "/run/y-agent-monitor-${slot}/ready" 15 || {
    echo "ERROR: monitor slot ${slot} did not write its readiness marker" >&2
    return 1
  }
  systemctl kill --kill-whom=main --signal=SIGUSR1 "y-agent-monitor@${slot}.service" || return 1
  wait_for_marker "/run/y-agent-monitor-${slot}/active" 10 || {
    echo "ERROR: monitor slot ${slot} did not become active" >&2
    return 1
  }
  systemctl is-active --quiet "y-agent-monitor@${slot}.service"
}

rollback_to_legacy() {
  systemctl stop y-agent-monitor@blue.service y-agent-worker@blue.service \
    y-agent-api@blue.service 2>/dev/null || true
  systemctl stop nginx 2>/dev/null || true
  systemctl enable "${LEGACY_UNITS[@]}" 2>/dev/null || true
  systemctl start y-agent-api.service 2>/dev/null || true
  systemctl start y-agent-worker.service 2>/dev/null || true
}


host_config() {
  local swapfile="/swapfile" swap_size_mb=2048
  if [ ! -f "$swapfile" ]; then
    if ! fallocate -l "${swap_size_mb}M" "$swapfile" 2>/dev/null; then
      dd if=/dev/zero of="$swapfile" bs=1M count="$swap_size_mb" status=none
    fi
    chmod 0600 "$swapfile"
    mkswap "$swapfile" >/dev/null
    echo "created ${swapfile} (${swap_size_mb}MB)"
  fi
  chmod 0600 "$swapfile"
  if ! swapon --show=NAME --noheadings 2>/dev/null | grep -qx "$swapfile"; then
    swapon "$swapfile"
    echo "enabled swap ${swapfile}"
  fi
  if ! grep -Eq "^${swapfile}[[:space:]]" /etc/fstab; then
    printf '%s none swap sw 0 0\n' "$swapfile" >> /etc/fstab
    echo "added ${swapfile} to /etc/fstab"
  fi
  install -d -m 0755 /etc/sysctl.d
  cat > /etc/sysctl.d/99-y-agent-memory.conf <<'SYSCTL'
vm.swappiness=10
vm.vfs_cache_pressure=50
SYSCTL
  sysctl -p /etc/sysctl.d/99-y-agent-memory.conf >/dev/null
  echo "applied vm.swappiness=10 vm.vfs_cache_pressure=50"

  if ! command -v amazon-cloudwatch-agent >/dev/null 2>&1 && [ ! -x /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent ]; then
    command -v dnf >/dev/null 2>&1 || {
      echo "ERROR: amazon-cloudwatch-agent is missing and dnf is unavailable" >&2
      exit 1
    }
    dnf install -y amazon-cloudwatch-agent
  fi
  install -d -m 0755 /opt/aws/amazon-cloudwatch-agent/etc
  install -m 0644 -o root -g root "${SCRIPT_DIR}/control-plane-cloudwatch-agent.json" \
    /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json
  systemctl enable amazon-cloudwatch-agent >/dev/null 2>&1 || true
  systemctl restart amazon-cloudwatch-agent
  systemctl is-active --quiet amazon-cloudwatch-agent
  echo "configured amazon-cloudwatch-agent (mem/swap/disk/procstat RSS)"
}

cmd="${1:-}"
case "$cmd" in
  install|host-config) ;;
  *)
    usage
    exit 1
    ;;
esac

require_root

if [ "$cmd" = "host-config" ]; then
  host_config
  echo "host-config applied: 2GB swap, sysctl memory tuning, amazon-cloudwatch-agent"
  exit 0
fi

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

if ! command -v nginx >/dev/null 2>&1; then
  command -v dnf >/dev/null 2>&1 || {
    echo "ERROR: nginx is missing and dnf is unavailable" >&2
    exit 1
  }
  dnf install -y nginx
fi

install -d -m 0755 -o root -g root "$STATE_DIR"
chown "$SERVICE_USER:$SERVICE_GROUP" "$STATE_DIR"
install -d -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" \
  "$SLOT_ROOT" "$APP_DIR" "$ENV_DIR"
install -d -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" \
  "$WEB_ROOT" "$WEB_ASSETS" "$WEB_RELEASES"
chown "$SERVICE_USER:$SERVICE_GROUP" "$WEB_ROOT" "$WEB_ASSETS" "$WEB_RELEASES"
chmod 0755 "$WEB_ROOT" "$WEB_ASSETS" "$WEB_RELEASES"

UV_BIN="$(find_uv "$SERVICE_HOME")" || {
  echo "ERROR: uv not found; install uv for ${SERVICE_USER} or set UV_BIN" >&2
  exit 1
}

for slot in "${SLOTS[@]}"; do
  write_port_env "$slot" "$(slot_port "$slot")"
done

active_slot=""
if [ -f "${STATE_DIR}/ACTIVE_SLOT" ]; then
  active_slot="$(tr -d '\r\n' < "${STATE_DIR}/ACTIVE_SLOT")"
fi
case "$active_slot" in
  blue|green) ;;
  *) active_slot="" ;;
esac
migration=0
if [ -z "$active_slot" ] || [ ! -f "$(slot_dir "$active_slot")/pyproject.toml" ]; then
  migration=1
  active_slot="blue"
fi
inactive_slot="green"
[ "$active_slot" = "green" ] && inactive_slot="blue"

for slot in "${SLOTS[@]}"; do
  dir="$(slot_dir "$slot")"
  install -d -m 0755 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$dir"
  if [ "$migration" -eq 1 ]; then
    install_source_to_slot "$slot" "$dir"
  elif [ ! -f "${dir}/pyproject.toml" ]; then
    install_source_to_slot "$slot" "$dir"
  fi
done

for slot in "${SLOTS[@]}"; do
  dir="$(slot_dir "$slot")"
  uv_sync_slot "$slot" "$dir"
done

install -m 0644 -o root -g root "${SCRIPT_DIR}/nginx-y-agent-api.conf" "$NGINX_CONF"
write_upstream "$active_slot" "$(slot_port "$active_slot")"
nginx -t

install_units
systemctl enable y-agent-host-metrics.timer
systemctl restart y-agent-host-metrics.timer

if [ "$migration" -eq 1 ]; then
  legacy_revision=""
  legacy_previous=""
  if [ -f "${APP_DIR}/REVISION" ]; then
    legacy_revision="$(tr -d '\r\n' < "${APP_DIR}/REVISION")"
  fi
  if [ -f "${APP_DIR}/REVISION_PREVIOUS" ]; then
    legacy_previous="$(tr -d '\r\n' < "${APP_DIR}/REVISION_PREVIOUS")"
  fi

  # Bring the blue API slot up on 8081 before stopping the legacy 8080 process.
  if ! systemctl start y-agent-api@blue.service; then
    echo "ERROR: blue API slot failed to start; legacy units left untouched" >&2
    systemctl stop y-agent-api@blue.service 2>/dev/null || true
    systemctl --no-pager status y-agent-api@blue.service >&2 || true
    journalctl -u y-agent-api@blue.service -n 80 --no-pager >&2 || true
    exit 1
  fi
  systemctl stop y-agent-api.service 2>/dev/null || true
  if ! systemctl enable --now nginx; then
    echo "ERROR: nginx failed to start on 8080; restoring legacy API" >&2
    systemctl stop y-agent-api@blue.service 2>/dev/null || true
    systemctl start y-agent-api.service 2>/dev/null || true
    nginx -t >&2 || true
    exit 1
  fi
  systemctl reload nginx

  if ! systemctl start y-agent-worker@blue.service; then
    echo "ERROR: blue SQS worker failed to start; restoring legacy units" >&2
    rollback_to_legacy
    exit 1
  fi
  wait_for_marker /run/y-agent-worker-blue/ready 15 || {
    echo "ERROR: blue SQS worker did not write its readiness marker; restoring legacy units" >&2
    rollback_to_legacy
    exit 1
  }
  for unit in "${LEGACY_UNITS[@]}"; do
    systemctl stop "$unit" 2>/dev/null || true
  done
  if ! activate_monitor blue; then
    echo "ERROR: blue monitor failed to activate; restoring legacy units" >&2
    rollback_to_legacy
    exit 1
  fi
  for unit in "${LEGACY_UNITS[@]}"; do
    systemctl disable "$unit" 2>/dev/null || true
  done

  ln -sfn "$(slot_dir blue)" "$CURRENT_LINK"
  for slot in "${SLOTS[@]}"; do
    write_roy_file "$(slot_dir "$slot")/REVISION" "$legacy_revision"
    if [ -n "$legacy_previous" ]; then
      write_roy_file "$(slot_dir "$slot")/REVISION_PREVIOUS" "$legacy_previous"
    fi
  done
  write_roy_file "${STATE_DIR}/ACTIVE_SLOT" "blue"
  rm -f "${STATE_DIR}/PREVIOUS_SLOT" "${STATE_DIR}/REVISION_PREVIOUS"
  write_roy_file "${STATE_DIR}/REVISION" "$legacy_revision"

  systemctl enable y-agent-api@blue.service y-agent-worker@blue.service \
    y-agent-monitor@blue.service
  systemctl enable --now y-agent-file-relay.service
  systemctl enable y-agent-scheduler.service
  systemctl restart y-agent-scheduler.service
  for unit in "${LEGACY_UNITS[@]}"; do
    rm -f "/etc/systemd/system/${unit}"
  done
  systemctl daemon-reload
else
  if systemctl is-active --quiet nginx; then
    systemctl reload nginx
  else
    systemctl enable --now nginx
  fi
  systemctl enable "y-agent-api@${active_slot}.service" \
    "y-agent-worker@${active_slot}.service" \
    "y-agent-monitor@${active_slot}.service"
  for service in "y-agent-api@${active_slot}.service" \
    "y-agent-worker@${active_slot}.service"; do
    if ! systemctl is-active --quiet "$service"; then
      systemctl start "$service"
    fi
  done
  if ! systemctl is-active --quiet "y-agent-monitor@${active_slot}.service"; then
    activate_monitor "$active_slot"
  fi
  systemctl enable y-agent-file-relay.service
  if ! systemctl is-active --quiet y-agent-file-relay.service; then
    systemctl start y-agent-file-relay.service
  fi
  systemctl enable y-agent-scheduler.service
  systemctl restart y-agent-scheduler.service
fi

if ! wait_for_health; then
  echo "ERROR: control plane API did not answer /api/health on 8080" >&2
  systemctl --no-pager status nginx "y-agent-api@${active_slot}.service" >&2 || true
  journalctl -u "y-agent-api@${active_slot}.service" -n 80 --no-pager >&2 || true
  exit 1
fi
if ! wait_for_relay_health; then
  echo "ERROR: file relay did not answer /health on 8090" >&2
  systemctl --no-pager status y-agent-file-relay.service >&2 || true
  journalctl -u y-agent-file-relay.service -n 80 --no-pager >&2 || true
  exit 1
fi
for unit in nginx "y-agent-api@${active_slot}.service" \
  "y-agent-worker@${active_slot}.service" \
  "y-agent-monitor@${active_slot}.service" y-agent-scheduler.service \
  y-agent-file-relay.service; do
  if ! systemctl is-active --quiet "$unit"; then
    echo "ERROR: ${unit} is not active" >&2
    systemctl --no-pager status "$unit" >&2 || true
    journalctl -u "$unit" -n 80 --no-pager >&2 || true
    exit 1
  fi
done

echo "control plane installed: active slot ${active_slot}, nginx + api/worker/monitor/scheduler/file-relay active, health ok on 8080/8090"
