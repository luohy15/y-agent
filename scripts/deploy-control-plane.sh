#!/usr/bin/env bash
# Zero-downtime control-plane deployment from the default node (todo 5093, 5105).
# Syncs the candidate into the inactive blue/green slot, verifies every new
# process before switching, then cuts over nginx and the SQS worker, hands off
# the detached-process monitor, and restarts the scheduler from /opt/y-agent/current.
#
# Target defaults come from the repo .env CONTROL_PLANE_* values written by
# scripts/control-plane-bootstrap.sh; explicit target flags override them.
#
# Usage:
#   scripts/deploy-control-plane.sh [target options] [--initial-install] [--rollback]

set -euo pipefail

APP_DIR="/opt/y-agent/app"
STATE_DIR="/opt/y-agent"
SLOT_ROOT="/opt/y-agent/slots"
CURRENT_LINK="/opt/y-agent/current"
SOURCE_PATHS=(api worker admin storage agent cli scripts pyproject.toml uv.lock)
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
RSYNC_RSH=""
SSH_MUX_DIR=""
REMOTE_SCRIPT=""
ROLLBACK=0
INITIAL_INSTALL=0

usage() {
  cat >&2 <<'EOF'
Usage: scripts/deploy-control-plane.sh [target options] [--initial-install] [--rollback]
Target options (defaults read from repo .env CONTROL_PLANE_* when omitted):
  --ssh ALIAS       use an ssh config alias
  --host HOST       control-plane host or user@host
  --user USER       ssh user for --host (default: roy)
  --key PATH        ssh private key for --host
  --port PORT       ssh port for --host (default: 22)
Modes:
  --initial-install migrate the legacy single-slot install to nginx + blue/green slots,
                    then deploy the candidate to the inactive slot
  --rollback        switch API, SQS worker, monitor, current/scheduler and state files
                    back to the previous slot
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
    --rollback) ROLLBACK=1; shift ;;
    --initial-install) INITIAL_INSTALL=1; shift ;;
    -h|--help) usage ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage ;;
  esac
done

if [ -n "$SSH_ALIAS" ] && [ -n "$TARGET_HOST" ]; then
  echo "ERROR: use either --ssh or --host, not both" >&2
  exit 1
fi
if [ "$ROLLBACK" -eq 1 ] && [ "$INITIAL_INSTALL" -eq 1 ]; then
  echo "ERROR: use either --rollback or --initial-install, not both" >&2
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
if [ -n "$SSH_ALIAS" ]; then
  SSH_TARGET="$SSH_ALIAS"
elif [ -n "$TARGET_HOST" ]; then
  if [[ "$TARGET_HOST" == *@* ]]; then
    SSH_TARGET="$TARGET_HOST"
  else
    SSH_TARGET="${TARGET_USER}@${TARGET_HOST}"
  fi
else
  echo "ERROR: --ssh/--host or CONTROL_PLANE_HOST/CONTROL_PLANE_ORIGIN_DOMAIN in ${ENV_FILE} is required" >&2
  exit 1
fi

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
if [ -n "$SSH_KEY" ]; then
  SSH_OPTS+=(-i "$SSH_KEY" -o IdentitiesOnly=yes)
fi
if [ "$PORT_SET" -eq 1 ] || [ -z "$SSH_ALIAS" ]; then
  SSH_OPTS+=(-p "$SSH_PORT")
fi
# Reuse one SSH connection (and its rsync transport) across all remote steps.
# The control path and remote helper script live in a short-lived /tmp dir so the
# Unix socket stays below the 108-byte limit.
SSH_MUX_DIR="$(mktemp -d /tmp/y-agent-cp-ssh.XXXXXX)"
SSH_OPTS+=(-o ControlMaster=auto -o "ControlPath=${SSH_MUX_DIR}/cm-%C" -o ControlPersist=60)
REMOTE_SCRIPT="${SSH_MUX_DIR}/remote.sh"
printf -v RSYNC_RSH '%q ' ssh "${SSH_OPTS[@]}"
RSYNC_RSH="${RSYNC_RSH% }"

cleanup_ssh_mux() {
  ssh -O exit "${SSH_OPTS[@]}" "$SSH_TARGET" >/dev/null 2>&1 || true
  if [ -n "${SSH_MUX_DIR:-}" ] && [ -d "$SSH_MUX_DIR" ]; then
    rm -rf -- "$SSH_MUX_DIR"
  fi
}
trap cleanup_ssh_mux EXIT

ssh_run() {
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}

cat > "$REMOTE_SCRIPT" <<'REMOTE'
set -euo pipefail

state_dir="/opt/y-agent"
slot_root="/opt/y-agent/slots"
app_dir="/opt/y-agent/app"
current_link="/opt/y-agent/current"
nginx_upstream="/etc/nginx/y-agent-api-upstream.conf"
nginx_conf="/etc/nginx/conf.d/y-agent-api.conf"
unit_templates=(y-agent-api@ y-agent-worker@ y-agent-monitor@ y-agent-scheduler y-agent-file-relay y-agent-host-metrics)
source_paths=(api worker admin storage agent cli scripts pyproject.toml uv.lock)
mode="${1:-}"

slot_dir() {
  printf '%s/%s' "$slot_root" "$1"
}

slot_port() {
  local slot="$1"
  local path="/etc/y-agent/api-${slot}.env"
  local port=""
  [ -f "$path" ] || return 1
  port="$(sed -n 's/^API_PORT=//p' "$path" | tail -n 1 | tr -d '\r')"
  case "$port" in
    ''|*[!0-9]*) return 1 ;;
  esac
  printf '%s' "$port"
}

slot_for_port() {
  local port="$1" candidate
  for candidate in blue green; do
    if [ "$(slot_port "$candidate" 2>/dev/null || true)" = "$port" ]; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}

ensure_dirs() {
  sudo -n install -d -m 0755 -o roy -g roy "$state_dir"
  sudo -n chown roy:roy "$state_dir"
  install -d -m 0755 "$slot_root" "$slot_root/blue" "$slot_root/green" "$app_dir"
}

read_state_file() {
  local path="$1"
  if [ -f "$path" ]; then
    tr -d '\r\n' < "$path"
  fi
}

read_slot_file() {
  local slot="$1" name="$2"
  read_state_file "$(slot_dir "$slot")/${name}"
}

write_file() {
  local path="$1" content="$2" tmp
  mkdir -p "$(dirname "$path")"
  tmp="${path}.tmp.$$"
  printf '%s\n' "$content" > "$tmp"
  mv "$tmp" "$path"
}

lock_hash_slot() {
  local slot="$1" dir
  dir="$(slot_dir "$slot")"
  (cd "$dir" 2>/dev/null && { sha256sum pyproject.toml uv.lock 2>/dev/null || true; } | sha256sum | cut -d' ' -f1) \
    || printf '%s' "-"
}

uv_sync_slot() {
  local slot="$1" dir uv_bin="${UV_BIN:-}"
  dir="$(slot_dir "$slot")"
  if [ -z "$uv_bin" ]; then
    if [ -x "$HOME/.local/bin/uv" ]; then uv_bin="$HOME/.local/bin/uv"; else uv_bin="$(command -v uv)"; fi
  fi
  if [ ! -x "${dir}/.venv/bin/python" ]; then
    (cd "$dir" && "$uv_bin" venv --python 3.13 .venv)
  fi
  (cd "$dir" && "$uv_bin" sync --locked)
}

service_state() {
  local state
  state="$(systemctl is-active "$1" 2>/dev/null || true)"
  printf '%s' "${state:-unknown}"
}

slot_state() {
  local slot="$1" active_count=0 service state
  for service in api worker monitor; do
    state="$(service_state "y-agent-${service}@${slot}.service")"
    [ "$state" = "active" ] && active_count=$((active_count + 1))
  done
  if [ "$active_count" -eq 3 ]; then
    printf 'active'
  elif [ "$active_count" -eq 0 ]; then
    printf 'inactive'
  else
    printf 'partial'
  fi
}

nginx_upstream_slot() {
  local port slot
  [ -f "$nginx_upstream" ] || { printf 'absent'; return 0; }
  port="$(sed -n 's/.*server[[:space:]]\+127\.0\.0\.1:\([0-9]\+\).*/\1/p' "$nginx_upstream" | head -n 1)"
  if slot="$(slot_for_port "$port")"; then
    printf '%s' "$slot"
  else
    printf 'unknown'
  fi
}

refresh_units() {
  local slot="$1" changed=0 unit src dst suffix
  for unit in "${unit_templates[@]}"; do
    src="$(slot_dir "$slot")/scripts/${unit}.service"
    dst="/etc/systemd/system/${unit}.service"
    if [ ! -f "$src" ]; then
      if [ "$unit" = "y-agent-file-relay" ] && [ -f "$dst" ]; then
        continue
      fi
      echo "ERROR: missing unit template ${src}" >&2
      return 1
    fi
    for suffix in .service .timer; do
      src="$(slot_dir "$slot")/scripts/${unit}${suffix}"
      dst="/etc/systemd/system/${unit}${suffix}"
      [ -f "$src" ] || continue
      if ! cmp -s "$src" "$dst" 2>/dev/null; then
        sudo -n install -m 0644 -o root -g root "$src" "$dst"
        changed=1
      fi
    done
  done
  if [ "$changed" -eq 1 ]; then
    sudo -n systemctl daemon-reload
  fi
}

is_active() {
  systemctl is-active --quiet "$1" 2>/dev/null
}

wait_marker() {
  local path="$1"
  local timeout="${2:-15}"
  local deadline=$((SECONDS + timeout))
  while [ "$SECONDS" -lt "$deadline" ]; do
    [ -f "$path" ] && return 0
    sleep 0.1
  done
  return 1
}

wait_health_port() {
  local port="$1" deadline=$((SECONDS + 30))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if curl -fsS --max-time 1 "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

wait_health_8080() {
  local deadline=$((SECONDS + 10))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if curl -fsS --max-time 1 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

wait_health_relay() {
  local deadline=$((SECONDS + 10))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if curl -fsS --max-time 1 "http://127.0.0.1:8090/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

restart_file_relay() {
  if [ ! -f "${current_link}/api/src/api/file_relay/app.py" ]; then
    if is_active y-agent-file-relay.service; then
      echo "WARN: current slot has no file relay module; keeping the running relay process" >&2
      wait_health_relay
    else
      echo "WARN: current slot has no file relay module; relay not started" >&2
    fi
    return 0
  fi
  sudo -n systemctl enable y-agent-file-relay.service >/dev/null 2>&1 || true
  if ! sudo -n systemctl restart y-agent-file-relay.service; then
    echo "ERROR: file relay restart failed" >&2
    return 1
  fi
  is_active y-agent-file-relay.service || {
    echo "ERROR: file relay is not active after restart" >&2
    return 1
  }
  wait_health_relay || {
    echo "ERROR: file relay did not answer health on 8090 after restart" >&2
    return 1
  }
}

restore_upstream_content() {
  local backup="$1"
  if [ -s "$backup" ]; then
    sudo -n install -m 0644 -o root -g root "$backup" "$nginx_upstream"
  else
    sudo -n rm -f "$nginx_upstream"
  fi
}

restore_nginx_conf_content() {
  local backup="$1"
  if [ -s "$backup" ]; then
    sudo -n install -m 0644 -o root -g root "$backup" "$nginx_conf"
  else
    sudo -n rm -f "$nginx_conf"
  fi
}

refresh_nginx_conf() {
  local slot="$1" src backup="${state_dir}/.nginx-api.previous"
  src="$(slot_dir "$slot")/scripts/nginx-y-agent-api.conf"
  [ -f "$src" ] || {
    echo "ERROR: missing nginx config template ${src}" >&2
    return 1
  }
  if [ -f "$nginx_conf" ]; then
    cat "$nginx_conf" > "$backup"
  else
    : > "$backup"
  fi
  if ! sudo -n install -m 0644 -o root -g root "$src" "${nginx_conf}.new"; then
    rm -f "$backup"
    return 1
  fi
  if ! sudo -n mv "${nginx_conf}.new" "$nginx_conf"; then
    restore_nginx_conf_content "$backup"
    rm -f "$backup"
    return 1
  fi
  if ! sudo -n nginx -t -q; then
    restore_nginx_conf_content "$backup"
    rm -f "$backup"
    echo "ERROR: nginx config test failed after installing ${src}" >&2
    return 1
  fi
  if ! sudo -n systemctl reload nginx; then
    restore_nginx_conf_content "$backup"
    sudo -n nginx -t -q >/dev/null 2>&1 || true
    sudo -n systemctl reload nginx >/dev/null 2>&1 || true
    rm -f "$backup"
    echo "ERROR: nginx reload failed after installing ${src}; restored previous config" >&2
    return 1
  fi
  rm -f "$backup"
}

write_upstream() {
  local slot="$1" port tmp backup="${state_dir}/.upstream.previous"
  port="$(slot_port "$slot")" || {
    echo "ERROR: missing API port env for slot ${slot}" >&2
    return 1
  }
  if [ -f "$nginx_upstream" ]; then
    cat "$nginx_upstream" > "$backup"
  else
    : > "$backup"
  fi
  tmp="$(mktemp)"
  cat > "$tmp" <<EOF
# Managed by scripts/control-plane-install.sh / deploy-control-plane.sh.
# Points 8080 at the active y-agent API slot.
upstream y-agent_api {
    server 127.0.0.1:${port};
    keepalive 32;
}
EOF
  sudo -n install -m 0644 -o root -g root "$tmp" "${nginx_upstream}.new"
  sudo -n mv "${nginx_upstream}.new" "$nginx_upstream"
  rm -f "$tmp"
  if ! sudo -n nginx -t -q; then
    restore_upstream_content "$backup"
    rm -f "$backup"
    echo "ERROR: nginx config test failed while switching upstream to ${slot}" >&2
    return 1
  fi
  if ! sudo -n systemctl reload nginx; then
    restore_upstream_content "$backup"
    sudo -n systemctl reload nginx >/dev/null 2>&1 || true
    rm -f "$backup"
    echo "ERROR: nginx reload failed while switching upstream to ${slot}" >&2
    return 1
  fi
  if ! wait_health_8080; then
    restore_upstream_content "$backup"
    sudo -n nginx -t -q >/dev/null 2>&1 || true
    sudo -n systemctl reload nginx >/dev/null 2>&1 || true
    rm -f "$backup"
    echo "ERROR: 8080 health failed after upstream switch to ${slot}; restored previous upstream" >&2
    return 1
  fi
  rm -f "$backup"
}

activate_monitor() {
  local slot="$1"
  sudo -n systemctl kill --kill-whom=main --signal=SIGUSR1 "y-agent-monitor@${slot}.service" || return 1
  wait_marker "/run/y-agent-monitor-${slot}/active" 10 || {
    echo "ERROR: monitor slot ${slot} did not become active" >&2
    return 1
  }
  is_active "y-agent-monitor@${slot}.service"
}

start_monitor_standby() {
  local slot="$1"
  sudo -n systemctl start "y-agent-monitor@${slot}.service" || return 1
  wait_marker "/run/y-agent-monitor-${slot}/ready" 15 || {
    echo "ERROR: monitor slot ${slot} did not write its readiness marker" >&2
    return 1
  }
}

stop_slot_services() {
  local slot="$1"
  sudo -n systemctl stop "y-agent-monitor@${slot}.service" \
    "y-agent-worker@${slot}.service" \
    "y-agent-api@${slot}.service" 2>/dev/null || true
}

enable_active_slot() {
  local slot="$1"
  sudo -n systemctl enable "y-agent-api@${slot}.service" \
    "y-agent-worker@${slot}.service" \
    "y-agent-monitor@${slot}.service" >/dev/null
}

disable_slot_services() {
  local slot="$1"
  sudo -n systemctl disable "y-agent-api@${slot}.service" \
    "y-agent-worker@${slot}.service" \
    "y-agent-monitor@${slot}.service" >/dev/null 2>&1 || true
}

recover_to_slot() {
  local old="$1" target="$2" old_worker old_monitor old_api target_monitor
  old_api="y-agent-api@${old}.service"
  old_worker="y-agent-worker@${old}.service"
  old_monitor="y-agent-monitor@${old}.service"
  target_monitor="y-agent-monitor@${target}.service"
  echo "recovering previous slot ${old}" >&2
  if ! is_active "$old_api"; then
    if ! sudo -n systemctl start "$old_api"; then
      echo "ERROR: recovery could not start ${old_api}; leaving ${target} in place" >&2
      return 1
    fi
  fi
  if ! write_upstream "$old"; then
    echo "ERROR: recovery could not switch nginx back to ${old}" >&2
    return 1
  fi
  sudo -n systemctl stop "y-agent-api@${target}.service" 2>/dev/null || true

  if ! is_active "$old_worker"; then
    if ! sudo -n systemctl start "$old_worker"; then
      echo "ERROR: recovery could not start ${old_worker}" >&2
      return 1
    fi
  fi
  wait_marker "/run/y-agent-worker-${old}/ready" 15 || {
    echo "ERROR: recovery worker ${old} did not become ready" >&2
    return 1
  }
  sudo -n systemctl stop "y-agent-worker@${target}.service" 2>/dev/null || true

  if ! is_active "$old_monitor"; then
    sudo -n systemctl stop "$target_monitor" 2>/dev/null || true
    if ! start_monitor_standby "$old"; then
      echo "ERROR: recovery could not start monitor standby ${old}" >&2
      return 1
    fi
    if ! activate_monitor "$old"; then
      echo "ERROR: recovery could not activate monitor ${old}" >&2
      return 1
    fi
  else
    sudo -n systemctl stop "$target_monitor" 2>/dev/null || true
  fi
  sudo -n systemctl stop "y-agent-monitor@${target}.service" 2>/dev/null || true

  ln -sfn "$(slot_dir "$old")" "$current_link"
  if ! sudo -n systemctl restart y-agent-scheduler.service; then
    echo "ERROR: recovery could not restart scheduler" >&2
    return 1
  fi
  if ! restart_file_relay; then
    echo "ERROR: recovery could not refresh the file relay" >&2
    return 1
  fi
  wait_health_8080 || {
    echo "ERROR: recovery health check on 8080 failed" >&2
    return 1
  }
  echo "recovered previous slot ${old}" >&2
}

deploy_candidate() {
  local candidate="$1" target="$2" old="$3" venv_ok="$4" before_locks="$5"
  local old_rev target_port old_api old_worker old_monitor target_api target_worker target_monitor
  local lock_changed=0 api_switched=0

  [ -n "$old" ] || {
    echo "ERROR: no active slot recorded; run --initial-install first" >&2
    return 1
  }
  old_rev="$(read_state_file "${state_dir}/REVISION")"
  old_api="y-agent-api@${old}.service"
  old_worker="y-agent-worker@${old}.service"
  old_monitor="y-agent-monitor@${old}.service"
  target_api="y-agent-api@${target}.service"
  target_worker="y-agent-worker@${target}.service"
  target_monitor="y-agent-monitor@${target}.service"
  target_port="$(slot_port "$target")" || {
    echo "ERROR: missing API port for slot ${target}" >&2
    return 1
  }
  is_active nginx || {
    echo "ERROR: nginx is not active; run control-plane-install.sh first" >&2
    return 1
  }
  if is_active "$target_api" || is_active "$target_worker" || is_active "$target_monitor"; then
    echo "ERROR: inactive slot ${target} still has active services; recover before deploying" >&2
    return 1
  fi

  refresh_units "$target"
  if ! sudo -n "${slot_dir "$target"}/scripts/control-plane-install.sh" host-config; then
    echo "ERROR: host-config failed for target slot ${target}" >&2
    return 1
  fi
  sudo -n systemctl enable y-agent-host-metrics.timer >/dev/null 2>&1 || true
  sudo -n systemctl restart y-agent-host-metrics.timer || true
  if [ "$venv_ok" != "yes" ] || [ "$before_locks" != "$(lock_hash_slot "$target")" ]; then
    uv_sync_slot "$target"
    lock_changed=1
  fi
  if ! (cd "$(slot_dir "$target")" && ./.venv/bin/python -c 'import scripts.control_plane.scheduler'); then
    echo "ERROR: candidate slot ${target} cannot import the scheduler" >&2
    return 1
  fi
  if ! refresh_nginx_conf "$target"; then
    return 1
  fi

  # API segment: start the target slot, verify it directly, switch nginx, drain old.
  if ! sudo -n systemctl start "$target_api"; then
    echo "ERROR: target API slot ${target} failed to start" >&2
    sudo -n systemctl stop "$target_api" 2>/dev/null || true
    return 1
  fi
  if ! wait_health_port "$target_port"; then
    echo "ERROR: target API slot ${target} did not answer health on ${target_port}" >&2
    sudo -n systemctl stop "$target_api" 2>/dev/null || true
    return 1
  fi
  if ! write_upstream "$target"; then
    sudo -n systemctl stop "$target_api" 2>/dev/null || true
    return 1
  fi
  api_switched=1
  if is_active "$old_api"; then
    if ! sudo -n systemctl stop "$old_api"; then
      echo "ERROR: old API slot ${old} failed to stop after cutover" >&2
      recover_to_slot "$old" "$target" || true
      return 1
    fi
    if is_active "$old_api"; then
      echo "ERROR: old API slot ${old} is still active after stop" >&2
      recover_to_slot "$old" "$target" || true
      return 1
    fi
  fi

  # Worker segment: start and verify the target SQS worker, then stop old.
  if ! sudo -n systemctl start "$target_worker"; then
    echo "ERROR: target SQS worker slot ${target} failed to start" >&2
    sudo -n systemctl stop "$target_worker" 2>/dev/null || true
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  if ! wait_marker "/run/y-agent-worker-${target}/ready" 15; then
    echo "ERROR: target SQS worker slot ${target} did not become ready" >&2
    sudo -n systemctl stop "$target_worker" 2>/dev/null || true
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  if ! is_active "$target_worker"; then
    echo "ERROR: target SQS worker slot ${target} is not active after ready marker" >&2
    sudo -n systemctl stop "$target_worker" 2>/dev/null || true
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  if is_active "$old_worker"; then
    if ! sudo -n systemctl stop "$old_worker"; then
      echo "ERROR: old SQS worker slot ${old} failed to stop" >&2
      recover_to_slot "$old" "$target" || true
      return 1
    fi
    if is_active "$old_worker"; then
      echo "ERROR: old SQS worker slot ${old} is still active after stop" >&2
      recover_to_slot "$old" "$target" || true
      return 1
    fi
  fi

  # Monitor segment: standby ready, old stopped and inactive, then activate target.
  if ! start_monitor_standby "$target"; then
    sudo -n systemctl stop "$target_monitor" 2>/dev/null || true
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  if is_active "$old_monitor"; then
    if ! sudo -n systemctl stop "$old_monitor"; then
      echo "ERROR: old monitor slot ${old} failed to stop" >&2
      sudo -n systemctl stop "$target_monitor" 2>/dev/null || true
      recover_to_slot "$old" "$target" || true
      return 1
    fi
    if is_active "$old_monitor"; then
      echo "ERROR: old monitor slot ${old} is still active after stop" >&2
      sudo -n systemctl stop "$target_monitor" 2>/dev/null || true
      recover_to_slot "$old" "$target" || true
      return 1
    fi
  fi
  if ! activate_monitor "$target"; then
    sudo -n systemctl stop "$target_monitor" 2>/dev/null || true
    recover_to_slot "$old" "$target" || true
    return 1
  fi

  # Current symlink + scheduler segment.
  ln -sfn "$(slot_dir "$target")" "$current_link"
  if ! sudo -n systemctl restart y-agent-scheduler.service; then
    echo "ERROR: scheduler restart failed" >&2
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  if ! is_active y-agent-scheduler.service; then
    echo "ERROR: scheduler is not active after restart" >&2
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  if ! restart_file_relay; then
    recover_to_slot "$old" "$target" || true
    return 1
  fi

  if [ "$api_switched" -ne 1 ]; then
    echo "ERROR: API cutover did not complete" >&2
    return 1
  fi
  if ! wait_health_8080; then
    echo "ERROR: final health check on 8080 failed" >&2
    recover_to_slot "$old" "$target" || true
    return 1
  fi
  write_file "$(slot_dir "$target")/REVISION" "$candidate"
  write_file "${state_dir}/REVISION_PREVIOUS" "$old_rev"
  write_file "${state_dir}/PREVIOUS_SLOT" "$old"
  write_file "${state_dir}/REVISION" "$candidate"
  write_file "${state_dir}/ACTIVE_SLOT" "$target"
  enable_active_slot "$target"
  disable_slot_services "$old"
  if [ "$lock_changed" -eq 1 ]; then
    echo "deployed revision=${candidate} slot=${target} previous_slot=${old} uv_sync=updated"
  else
    echo "deployed revision=${candidate} slot=${target} previous_slot=${old} uv_sync=reused"
  fi
}

rollback_candidate() {
  local old current_rev previous_rev previous_slot
  old="$(read_state_file "${state_dir}/ACTIVE_SLOT")"
  previous_slot="$(read_state_file "${state_dir}/PREVIOUS_SLOT")"
  current_rev="$(read_state_file "${state_dir}/REVISION")"
  previous_rev="$(read_state_file "${state_dir}/REVISION_PREVIOUS")"
  case "$old" in blue|green) ;; *) echo "ERROR: invalid ACTIVE_SLOT ${old}" >&2; return 1 ;; esac
  case "$previous_slot" in blue|green) ;; *) echo "ERROR: no previous slot recorded" >&2; return 1 ;; esac
  [ "$old" != "$previous_slot" ] || { echo "ERROR: previous slot equals active slot" >&2; return 1; }
  [ -n "$previous_rev" ] || { echo "ERROR: REVISION_PREVIOUS is empty" >&2; return 1; }
  if [ ! -f "$(slot_dir "$previous_slot")/pyproject.toml" ] || [ ! -x "$(slot_dir "$previous_slot")/.venv/bin/python" ]; then
    echo "ERROR: previous slot ${previous_slot} is missing source or venv" >&2
    return 1
  fi
  is_active nginx || { echo "ERROR: nginx is not active" >&2; return 1; }
  refresh_units "$previous_slot"

  # API
  if ! is_active "y-agent-api@${previous_slot}.service"; then
    sudo -n systemctl start "y-agent-api@${previous_slot}.service" || {
      echo "ERROR: rollback API slot ${previous_slot} failed to start" >&2
      return 1
    }
  fi
  wait_health_port "$(slot_port "$previous_slot")" || {
    echo "ERROR: rollback API slot ${previous_slot} health failed" >&2
    return 1
  }
  write_upstream "$previous_slot" || return 1
  sudo -n systemctl stop "y-agent-api@${old}.service" 2>/dev/null || true

  # SQS worker
  if ! is_active "y-agent-worker@${previous_slot}.service"; then
    sudo -n systemctl start "y-agent-worker@${previous_slot}.service" || {
      echo "ERROR: rollback SQS worker slot ${previous_slot} failed to start" >&2
      return 1
    }
  fi
  wait_marker "/run/y-agent-worker-${previous_slot}/ready" 15 || {
    echo "ERROR: rollback SQS worker slot ${previous_slot} did not become ready" >&2
    return 1
  }
  if ! is_active "y-agent-worker@${previous_slot}.service"; then
    echo "ERROR: rollback SQS worker slot ${previous_slot} is not active after ready marker" >&2
    return 1
  fi
  sudo -n systemctl stop "y-agent-worker@${old}.service" 2>/dev/null || true

  # Monitor: previous standby, stop old, activate.
  local previous_monitor_started=0
  if ! is_active "y-agent-monitor@${previous_slot}.service"; then
    start_monitor_standby "$previous_slot" || {
      echo "ERROR: rollback monitor slot ${previous_slot} standby failed" >&2
      return 1
    }
    previous_monitor_started=1
  fi
  if is_active "y-agent-monitor@${old}.service"; then
    sudo -n systemctl stop "y-agent-monitor@${old}.service" || {
      echo "ERROR: active monitor slot ${old} failed to stop during rollback" >&2
      return 1
    }
  fi
  if [ "$previous_monitor_started" -eq 1 ]; then
    activate_monitor "$previous_slot" || {
      echo "ERROR: rollback monitor slot ${previous_slot} activation failed" >&2
      return 1
    }
  fi

  ln -sfn "$(slot_dir "$previous_slot")" "$current_link"
  sudo -n systemctl restart y-agent-scheduler.service || {
    echo "ERROR: scheduler restart failed during rollback" >&2
    return 1
  }
  if ! is_active y-agent-scheduler.service; then
    echo "ERROR: scheduler is not active after rollback restart" >&2
    return 1
  fi
  if ! restart_file_relay; then
    echo "ERROR: rollback could not refresh the file relay" >&2
    return 1
  fi
  wait_health_8080 || {
    echo "ERROR: rollback health check on 8080 failed" >&2
    return 1
  }

  write_file "${state_dir}/ACTIVE_SLOT" "$previous_slot"
  write_file "${state_dir}/PREVIOUS_SLOT" "$old"
  write_file "${state_dir}/REVISION" "$previous_rev"
  write_file "${state_dir}/REVISION_PREVIOUS" "$current_rev"
  enable_active_slot "$previous_slot"
  disable_slot_services "$old"
  echo "rolled back revision=${previous_rev} slot=${previous_slot} previous_slot=${old}"
}

case "$mode" in
  state)
    ensure_dirs
    current="$(read_state_file "${state_dir}/REVISION")"
    previous_rev="$(read_state_file "${state_dir}/REVISION_PREVIOUS")"
    active_slot="$(read_state_file "${state_dir}/ACTIVE_SLOT")"
    previous_slot="$(read_state_file "${state_dir}/PREVIOUS_SLOT")"
    case "$active_slot" in
      blue) target_slot="green" ;;
      green) target_slot="blue" ;;
      *) active_slot=""; target_slot="blue" ;;
    esac
    printf 'revision=%s\n' "$current"
    printf 'revision_previous=%s\n' "$previous_rev"
    printf 'active_slot=%s\n' "$active_slot"
    printf 'previous_slot=%s\n' "$previous_slot"
    printf 'target_slot=%s\n' "$target_slot"
    printf 'nginx=%s\n' "$(service_state nginx)"
    printf 'nginx_upstream=%s\n' "$(nginx_upstream_slot)"
    printf 'scheduler=%s\n' "$(service_state y-agent-scheduler.service)"
    for slot in blue green; do
      printf 'slot_%s=%s\n' "$slot" "$(slot_state "$slot")"
      printf 'slot_%s_revision=%s\n' "$slot" "$(read_slot_file "$slot" REVISION)"
      printf 'slot_%s_venv=%s\n' "$slot" "$(if [ -x "$(slot_dir "$slot")/.venv/bin/python" ]; then printf yes; else printf no; fi)"
      printf 'slot_%s_locks=%s\n' "$slot" "$(lock_hash_slot "$slot")"
      for service in api worker monitor; do
        printf 'slot_%s_%s=%s\n' "$slot" "$service" "$(service_state "y-agent-${service}@${slot}.service")"
      done
    done
    ;;
  deploy)
    candidate="$2"
    target="$3"
    old="$4"
    venv_ok="$5"
    before_locks="$6"
    case "$target" in blue|green) ;; *) echo "ERROR: invalid target slot ${target}" >&2; exit 1 ;; esac
    case "$old" in blue|green) ;; *) echo "ERROR: invalid active slot ${old}" >&2; exit 1 ;; esac
    case "$candidate" in
      *[!0-9a-f]*|'') echo "ERROR: invalid candidate SHA ${candidate}" >&2; exit 1 ;;
    esac
    [ "${#candidate}" -eq 40 ] || { echo "ERROR: invalid candidate SHA length" >&2; exit 1; }
    ensure_dirs
    deploy_candidate "$candidate" "$target" "$old" "$venv_ok" "$before_locks"
    ;;
  initial)
    candidate="${2:-}"
    case "$candidate" in
      *[!0-9a-f]*|'') echo "ERROR: invalid candidate SHA ${candidate}" >&2; exit 1 ;;
    esac
    [ "${#candidate}" -eq 40 ] || { echo "ERROR: invalid candidate SHA length" >&2; exit 1; }
    ensure_dirs
    if ! sudo -n "${app_dir}/scripts/control-plane-install.sh" install; then
      echo "ERROR: initial install failed; legacy or installed state kept; fix the failure and rerun --initial-install" >&2
      exit 1
    fi
    if ! sudo -n "${app_dir}/scripts/control-plane-install.sh" host-config; then
      echo "ERROR: host-config failed during initial install" >&2
      exit 1
    fi
    write_file "$(slot_dir blue)/REVISION" "$candidate"
    write_file "$(slot_dir green)/REVISION" "$candidate"
    write_file "${state_dir}/REVISION" "$candidate"
    rm -f "${state_dir}/REVISION_PREVIOUS" "${state_dir}/PREVIOUS_SLOT"
    echo "initial install complete"
    ;;
  rollback)
    ensure_dirs
    rollback_candidate
    ;;
  *)
    echo "ERROR: unknown remote mode: ${mode}" >&2
    exit 1
    ;;
esac
REMOTE

chmod 0700 "$REMOTE_SCRIPT"

state_value() {
  local key="$1" state="$2"
  printf '%s\n' "$state" | sed -n "s/^${key}=//p"
}

sync_source() {
  local dest="$1"
  rsync -az --delete \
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
    -e "$RSYNC_RSH" \
    -- "${SOURCE_PATHS[@]/#/${ROOT}/}" "${SSH_TARGET}:${dest}/"
}

elapsed_since() {
  local start_ms="$1" elapsed_ms
  elapsed_ms=$(( $(date +%s%3N) - start_ms ))
  printf '%d.%03ds (%dms)' \
    $((elapsed_ms / 1000)) $((elapsed_ms % 1000)) "$elapsed_ms"
}

START_MS="$(date +%s%3N)"

if [ "$ROLLBACK" -eq 1 ]; then
  ssh_run "bash -s -- rollback" < "$REMOTE_SCRIPT" || exit 1
  echo "rollback elapsed=$(elapsed_since "$START_MS")"
  exit 0
fi

if ! git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "ERROR: ${ROOT} is not a git checkout" >&2
  exit 1
fi
if [ -n "$(git -C "$ROOT" status --porcelain)" ]; then
  echo "ERROR: working tree is not clean; commit before deploying" >&2
  git -C "$ROOT" status --short >&2
  exit 1
fi
candidate="$(git -C "$ROOT" rev-parse HEAD)"
if [[ ! "$candidate" =~ ^[0-9a-f]{40}$ ]]; then
  echo "ERROR: invalid candidate SHA: ${candidate}" >&2
  exit 1
fi

state="$(ssh_run "bash -s -- state" < "$REMOTE_SCRIPT")"
active_slot="$(state_value active_slot "$state")"

if [ "$INITIAL_INSTALL" -eq 1 ]; then
  sync_source "$APP_DIR"
  ssh_run "bash -s -- initial '${candidate}'" < "$REMOTE_SCRIPT" || exit 1
  state="$(ssh_run "bash -s -- state" < "$REMOTE_SCRIPT")"
  active_slot="$(state_value active_slot "$state")"
fi

if [ -z "$active_slot" ]; then
  echo "ERROR: no active slot recorded; run with --initial-install after installing the new units" >&2
  exit 1
fi
target_slot="$(state_value target_slot "$state")"
case "$target_slot" in
  blue|green) ;;
  *) echo "ERROR: unable to determine target slot" >&2; exit 1 ;;
esac
for service in api worker monitor; do
  if [ "$(state_value "slot_${target_slot}_${service}" "$state")" = "active" ]; then
    echo "ERROR: inactive slot ${target_slot} still has active ${service}; recover before deploying" >&2
    exit 1
  fi
done
venv_ok="$(state_value "slot_${target_slot}_venv" "$state")"
before_locks="$(state_value "slot_${target_slot}_locks" "$state")"

sync_source "${SLOT_ROOT}/${target_slot}"

if ! ssh_run "bash -s -- deploy '${candidate}' '${target_slot}' '${active_slot}' '${venv_ok}' '${before_locks}'" < "$REMOTE_SCRIPT"; then
  echo "ERROR: deployment failed for candidate ${candidate}; previous serving slot ${active_slot} was kept or restored" >&2
  exit 1
fi

if [ "$INITIAL_INSTALL" -eq 1 ]; then
  echo "deployed revision=${candidate} elapsed=$(elapsed_since "$START_MS") initial-install"
else
  echo "deployed revision=${candidate} elapsed=$(elapsed_since "$START_MS")"
fi
