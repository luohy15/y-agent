#!/usr/bin/env bash
# Fast code-only deployment from the default node to the persistent control plane (todo 5093).
# Syncs source over a multiplexed SSH connection, conditionally runs uv sync,
# refreshes changed systemd unit templates, restarts the API unit first and waits
# for readiness, then restarts worker and scheduler and verifies health/active state,
# records REVISION and keeps a previous snapshot for --rollback. Prints elapsed time.
#
# Target defaults come from the repo .env CONTROL_PLANE_* values written by
# scripts/control-plane-bootstrap.sh; explicit target flags override them.
#
# Usage:
#   scripts/deploy-control-plane.sh [target options] [--initial-install] [--rollback]

set -euo pipefail

APP_DIR="/opt/y-agent/app"
SNAPSHOT_DIR="/opt/y-agent/snapshots"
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
  --initial-install first sync: rsync source, run remote control-plane-install.sh install,
                    verify A5, then write REVISION
  --rollback        restore the previous snapshot and REVISION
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

app="/opt/y-agent/app"
snap_root="/opt/y-agent/snapshots"
units=(y-agent-api y-agent-worker y-agent-scheduler)
source_paths=(api worker admin storage agent cli scripts pyproject.toml uv.lock)
mode="${1:-}"

read_revision() {
  local name="$1"
  if [ -f "${app}/${name}" ]; then
    tr -d '\r' < "${app}/${name}"
  fi
}

ensure_dirs() {
  sudo -n install -d -m 0755 -o roy -g roy "$app" "$snap_root"
}

snapshot_current() {
  local revision="$1"
  [ -n "$revision" ] || return 0
  local snap="${snap_root}/${revision}"
  if [ -d "$snap" ]; then
    return 0
  fi
  local tmp="${snap_root}/.tmp-${revision}-$$" path
  rm -rf "$tmp"
  mkdir -p "$tmp"
  for path in "${source_paths[@]}"; do
    [ -e "${app}/${path}" ] || continue
    cp -al "${app}/${path}" "$tmp/"
  done
  mv "$tmp" "$snap"
}

lock_hash() {
  (cd "$app" && { sha256sum pyproject.toml uv.lock 2>/dev/null || true; } | sha256sum | cut -d' ' -f1)
}

uv_sync() {
  cd "$app"
  local uv_bin="${UV_BIN:-}"
  if [ -z "$uv_bin" ]; then
    if [ -x "$HOME/.local/bin/uv" ]; then uv_bin="$HOME/.local/bin/uv"; else uv_bin="$(command -v uv)"; fi
  fi
  if [ ! -x "${app}/.venv/bin/python" ]; then
    "$uv_bin" venv --python 3.13 .venv
  fi
  "$uv_bin" sync --locked
}

restore_source() {
  local revision="$1"
  local snap="${snap_root}/${revision}"
  if [ ! -d "$snap" ]; then
    echo "ERROR: missing snapshot ${snap}" >&2
    return 1
  fi
  local before_locks after_locks
  before_locks="$(lock_hash)"
  rm -rf "${app}/api" "${app}/worker" "${app}/admin" "${app}/storage" \
    "${app}/agent" "${app}/cli" "${app}/scripts" \
    "${app}/pyproject.toml" "${app}/uv.lock"
  cp -a "${snap}/." "${app}/"
  after_locks="$(lock_hash)"
  if [ "$before_locks" != "$after_locks" ]; then
    uv_sync
  fi
}

write_revision() {
  local revision="$1" previous="$2"
  printf '%s\n' "$revision" > "${app}/REVISION"
  if [ -n "$previous" ] && [ "$previous" != "$revision" ]; then
    printf '%s\n' "$previous" > "${app}/REVISION_PREVIOUS"
  else
    rm -f "${app}/REVISION_PREVIOUS"
  fi
}

refresh_units() {
  local changed=0 unit src dst
  for unit in "${units[@]}"; do
    src="${app}/scripts/${unit}.service"
    dst="/etc/systemd/system/${unit}.service"
    [ -f "$src" ] || continue
    if ! cmp -s "$src" "$dst" 2>/dev/null; then
      sudo -n install -m 0644 -o root -g root "$src" "$dst"
      changed=1
    fi
  done
  if [ "$changed" -eq 1 ]; then
    sudo -n systemctl daemon-reload
  fi
}

wait_ready() {
  local deadline=$((SECONDS + 30)) ready unit
  while [ "$SECONDS" -lt "$deadline" ]; do
    ready=yes
    for unit in "${units[@]}"; do
      if ! systemctl is-active --quiet "${unit}.service" 2>/dev/null; then
        ready=no
      fi
    done
    if [ "$ready" = "yes" ] && curl -fsS --max-time 1 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.1
  done
  for unit in "${units[@]}"; do
    if ! systemctl is-active --quiet "${unit}.service" 2>/dev/null; then
      echo "ERROR: ${unit}.service is not active" >&2
    fi
  done
  echo "ERROR: control plane API /api/health failed" >&2
  return 1
}

restart_and_validate() {
  sudo -n systemctl restart y-agent-api.service || return 1
  wait_ready || return 1
  sudo -n systemctl restart y-agent-worker.service y-agent-scheduler.service || return 1
  wait_ready
}

verify_control_plane_a5() {
  local unit
  for unit in "${units[@]}"; do
    if ! systemctl is-active --quiet "${unit}.service"; then
      echo "ERROR: ${unit}.service is not active" >&2
      return 1
    fi
  done
  curl -fsS --max-time 5 http://127.0.0.1:8080/api/health >/dev/null
  sudo -n true
  if command -v uv >/dev/null 2>&1; then
    uv --version >/dev/null
  else
    "$HOME/.local/bin/uv" --version >/dev/null
  fi
  rsync --version >/dev/null
  id -u roy >/dev/null
  test ! -e /Users/roy/luohy15
  test ! -w /Users
  echo "A5 verified: units active, health ok, sudo/uv/rsync ok, workspace isolated"
}

case "$mode" in
  state)
    ensure_dirs
    current="$(read_revision REVISION)"
    snapshot_current "$current"
    venv_ok=no
    if [ -x "${app}/.venv/bin/python" ]; then venv_ok=yes; fi
    printf 'current=%s\n' "$current"
    printf 'venv_ok=%s\n' "$venv_ok"
    printf 'locks=%s\n' "$(lock_hash)"
    ;;
  deploy)
    candidate="$2"
    previous="$3"
    venv_ok="$4"
    before_locks="$5"
    after_locks="$(lock_hash)"
    if [ "$venv_ok" != "yes" ] || [ "$before_locks" != "$after_locks" ]; then
      uv_sync
    fi
    refresh_units
    if ! restart_and_validate; then
      exit 1
    fi
    write_revision "$candidate" "$previous"
    ;;
  initial)
    candidate="$2"
    previous="$3"
    if ! sudo -n "${app}/scripts/control-plane-install.sh" install; then
      echo "ERROR: initial install failed for candidate ${candidate}; instance kept; fix the failure and rerun --initial-install" >&2
      exit 1
    fi
    if ! verify_control_plane_a5; then
      echo "ERROR: initial install A5 verification failed for candidate ${candidate}; instance kept; fix the failure and rerun --initial-install" >&2
      exit 1
    fi
    write_revision "$candidate" "$previous"
    ;;
  rollback)
    current="$(read_revision REVISION)"
    previous="$(read_revision REVISION_PREVIOUS)"
    if [ -z "$current" ]; then
      echo "ERROR: ${app}/REVISION is empty; nothing to roll back" >&2
      exit 1
    fi
    if [ -z "$previous" ]; then
      echo "ERROR: ${app}/REVISION_PREVIOUS is empty; no rollback snapshot recorded" >&2
      exit 1
    fi
    ensure_dirs
    if [ ! -d "${snap_root}/${previous}" ]; then
      echo "ERROR: missing rollback snapshot ${snap_root}/${previous}" >&2
      exit 1
    fi
    snapshot_current "$current"
    restore_source "$previous"
    write_revision "$previous" "$current"
    if ! restart_and_validate; then
      echo "ERROR: rollback validation failed for ${previous}" >&2
      exit 1
    fi
    echo "rolled back revision=${previous}"
    ;;
  restore)
    revision="$2"
    restore_source "$revision"
    refresh_units
    restart_and_validate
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
    -- "${SOURCE_PATHS[@]/#/${ROOT}/}" "${SSH_TARGET}:${APP_DIR}/"
}

elapsed_since() {
  local start_ms="$1" elapsed_ms
  elapsed_ms=$(( $(date +%s%3N) - start_ms ))
  printf '%d.%03ds (%dms)' \
    $((elapsed_ms / 1000)) $((elapsed_ms % 1000)) "$elapsed_ms"
}

START_MS="$(date +%s%3N)"

if [ "$ROLLBACK" -eq 1 ]; then
  rolled_back="$(ssh_run "bash -s -- rollback" < "$REMOTE_SCRIPT")"
  echo "${rolled_back} elapsed=$(elapsed_since "$START_MS")"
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
current="$(state_value current "$state")"

if [ "$INITIAL_INSTALL" -eq 1 ]; then
  sync_source
  if ! ssh_run "bash -s -- initial '${candidate}' '${current}'" < "$REMOTE_SCRIPT"; then
    exit 1
  fi
  echo "deployed revision=${candidate} elapsed=$(elapsed_since "$START_MS") initial-install"
  exit 0
fi

venv_ok="$(state_value venv_ok "$state")"
before_locks="$(state_value locks "$state")"

sync_source

if ! ssh_run "bash -s -- deploy '${candidate}' '${current}' '${venv_ok}' '${before_locks}'" < "$REMOTE_SCRIPT"; then
  echo "ERROR: validation failed for candidate ${candidate}" >&2
  if [ -n "$current" ]; then
    echo "restoring previous revision ${current}" >&2
    if ssh_run "bash -s -- restore '${current}'" < "$REMOTE_SCRIPT"; then
      echo "restored ${current} after failed deploy" >&2
    else
      echo "ERROR: automatic restore of ${current} failed; use --rollback after inspection" >&2
    fi
  fi
  exit 1
fi

echo "deployed revision=${candidate} elapsed=$(elapsed_since "$START_MS")"
