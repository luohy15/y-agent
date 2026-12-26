#!/usr/bin/env bash
# Fast code-only deployment from the default node to the persistent control plane (todo 5093).
# Syncs source over SSH, conditionally runs uv sync, restarts the three systemd
# units, verifies health/active state, records REVISION and keeps a previous
# snapshot for --rollback. Prints elapsed time.
#
# Target defaults come from the repo .env CONTROL_PLANE_* values written by
# scripts/control-plane-bootstrap.sh; explicit target flags override them.
#
# Usage:
#   scripts/deploy-control-plane.sh [target options] [--initial-install] [--rollback]

set -euo pipefail

APP_DIR="/opt/y-agent/app"
SNAPSHOT_DIR="/opt/y-agent/snapshots"
UNITS=(y-agent-api y-agent-worker y-agent-scheduler)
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
printf -v RSYNC_RSH '%q ' ssh "${SSH_OPTS[@]}"
RSYNC_RSH="${RSYNC_RSH% }"

ssh_run() {
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}

ensure_remote_dirs() {
  ssh_run "sudo -n install -d -m 0755 -o roy -g roy '${APP_DIR}' '${SNAPSHOT_DIR}'" >/dev/null
}

read_revision() {
  local name="$1"
  ssh_run "cat '${APP_DIR}/${name}' 2>/dev/null || true" | tr -d '\r\n'
}

snapshot_remote() {
  local revision="$1"
  [ -n "$revision" ] || return 0
  ssh_run "bash -s -- '${APP_DIR}' '${SNAPSHOT_DIR}' '${revision}'" <<'REMOTE'
set -euo pipefail
app=$1
snap_root=$2
revision=$3
snap="$snap_root/$revision"
if [ -d "$snap" ]; then
  exit 0
fi
tmp="$snap_root/.tmp-$revision-$$"
rm -rf "$tmp"
mkdir -p "$tmp"
for path in api worker admin storage agent cli scripts pyproject.toml uv.lock; do
  [ -e "$app/$path" ] || continue
  cp -al "$app/$path" "$tmp/"
done
mv "$tmp" "$snap"
REMOTE
}

write_remote_revision() {
  local revision="$1" previous="$2"
  ssh_run "bash -s -- '${APP_DIR}' '${revision}' '${previous}'" <<'REMOTE'
set -euo pipefail
app=$1
revision=$2
previous=$3
printf '%s\n' "$revision" > "$app/REVISION"
if [ -n "$previous" ] && [ "$previous" != "$revision" ]; then
  printf '%s\n' "$previous" > "$app/REVISION_PREVIOUS"
else
  rm -f "$app/REVISION_PREVIOUS"
fi
REMOTE
}

restore_source() {
  local revision="$1"
  ssh_run "bash -s -- '${APP_DIR}' '${SNAPSHOT_DIR}' '${revision}'" <<'REMOTE'
set -euo pipefail
app=$1
snap_root=$2
revision=$3
snap="$snap_root/$revision"
if [ ! -d "$snap" ]; then
  echo "ERROR: missing snapshot $snap" >&2
  exit 1
fi
before_locks="$(cd "$app" && sha256sum pyproject.toml uv.lock 2>/dev/null || true)"
rm -rf "$app/api" "$app/worker" "$app/admin" "$app/storage" "$app/agent" \
  "$app/cli" "$app/scripts" "$app/pyproject.toml" "$app/uv.lock"
cp -a "$snap"/. "$app"/
after_locks="$(cd "$app" && sha256sum pyproject.toml uv.lock 2>/dev/null || true)"
if [ "$before_locks" != "$after_locks" ]; then
  uv_bin="${UV_BIN:-}"
  if [ -z "$uv_bin" ]; then
    if [ -x "$HOME/.local/bin/uv" ]; then uv_bin="$HOME/.local/bin/uv"; else uv_bin="$(command -v uv)"; fi
  fi
  (cd "$app" && "$uv_bin" sync --locked)
fi
REMOTE
}

restart_and_validate() {
  ssh_run "sudo -n systemctl restart '${UNITS[0]}.service' '${UNITS[1]}.service' '${UNITS[2]}.service'" >/dev/null
  ssh_run "bash -s" <<'REMOTE'
set -u
for unit in y-agent-api y-agent-worker y-agent-scheduler; do
  active=no
  attempt=0
  while [ "$attempt" -lt 20 ]; do
    if sudo -n systemctl is-active --quiet "$unit.service" 2>/dev/null; then
      active=yes
      break
    fi
    attempt=$((attempt + 1))
    sleep 0.5
  done
  if [ "$active" != "yes" ]; then
    echo "ERROR: ${unit}.service is not active" >&2
    exit 1
  fi
done
attempt=0
while [ "$attempt" -lt 30 ]; do
  if curl -fsS --max-time 3 http://127.0.0.1:8080/api/health >/dev/null 2>&1; then
    exit 0
  fi
  attempt=$((attempt + 1))
  sleep 0.5
done
echo "ERROR: control plane API /api/health failed" >&2
exit 1
REMOTE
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

verify_control_plane_a5() {
  ssh_run "bash -s" <<'REMOTE'
set -euo pipefail
for unit in y-agent-api y-agent-worker y-agent-scheduler; do
  if ! systemctl is-active --quiet "${unit}.service"; then
    echo "ERROR: ${unit}.service is not active" >&2
    exit 1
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
REMOTE
}

elapsed_since() {
  local start_ms="$1" elapsed_ms
  elapsed_ms=$(( $(date +%s%3N) - start_ms ))
  printf '%d.%03ds (%dms)' \
    $((elapsed_ms / 1000)) $((elapsed_ms % 1000)) "$elapsed_ms"
}

START_MS="$(date +%s%3N)"

if [ "$ROLLBACK" -eq 1 ]; then
  current="$(read_revision REVISION)"
  previous="$(read_revision REVISION_PREVIOUS)"
  if [ -z "$current" ]; then
    echo "ERROR: ${APP_DIR}/REVISION is empty; nothing to roll back" >&2
    exit 1
  fi
  if [ -z "$previous" ]; then
    echo "ERROR: ${APP_DIR}/REVISION_PREVIOUS is empty; no rollback snapshot recorded" >&2
    exit 1
  fi
  ensure_remote_dirs
  if ! ssh_run "test -d '${SNAPSHOT_DIR}/${previous}'"; then
    echo "ERROR: missing rollback snapshot ${SNAPSHOT_DIR}/${previous}" >&2
    exit 1
  fi
  snapshot_remote "$current"
  restore_source "$previous"
  write_remote_revision "$previous" "$current"
  if ! restart_and_validate; then
    echo "ERROR: rollback validation failed for ${previous}" >&2
    exit 1
  fi
  echo "rolled back revision=${previous} elapsed=$(elapsed_since "$START_MS")"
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

if [ "$INITIAL_INSTALL" -eq 1 ]; then
  ensure_remote_dirs
  current="$(read_revision REVISION)"
  snapshot_remote "$current"
  sync_source
  if ! ssh_run "sudo -n '${APP_DIR}/scripts/control-plane-install.sh' install"; then
    echo "ERROR: initial install failed for candidate ${candidate}; instance kept; run scripts/control-plane-cutover.sh enable-triggers to restore Lambda" >&2
    exit 1
  fi
  if ! verify_control_plane_a5; then
    echo "ERROR: initial install A5 verification failed for candidate ${candidate}; instance kept; run scripts/control-plane-cutover.sh enable-triggers to restore Lambda" >&2
    exit 1
  fi
  write_remote_revision "$candidate" "$current"
  echo "deployed revision=${candidate} elapsed=$(elapsed_since "$START_MS") initial-install"
  exit 0
fi

ensure_remote_dirs
current="$(read_revision REVISION)"
snapshot_remote "$current"

before_locks="$(ssh_run "cd '${APP_DIR}' && sha256sum pyproject.toml uv.lock 2>/dev/null || true")"
venv_ok="$(ssh_run "test -x '${APP_DIR}/.venv/bin/python' && echo yes || echo no")"

sync_source

after_locks="$(ssh_run "cd '${APP_DIR}' && sha256sum pyproject.toml uv.lock 2>/dev/null || true")"
if [ "$venv_ok" != "yes" ] || [ "$before_locks" != "$after_locks" ]; then
  ssh_run "bash -s -- '${APP_DIR}'" <<'REMOTE'
set -euo pipefail
app=$1
cd "$app"
uv_bin="${UV_BIN:-}"
if [ -z "$uv_bin" ]; then
  if [ -x "$HOME/.local/bin/uv" ]; then uv_bin="$HOME/.local/bin/uv"; else uv_bin="$(command -v uv)"; fi
fi
if [ ! -x "$app/.venv/bin/python" ]; then
  "$uv_bin" venv --python 3.13 .venv
fi
"$uv_bin" sync --locked
REMOTE
fi

if ! restart_and_validate; then
  echo "ERROR: validation failed for candidate ${candidate}" >&2
  if [ -n "$current" ]; then
    echo "restoring previous revision ${current}" >&2
    if restore_source "$current" && restart_and_validate; then
      echo "restored ${current} after failed deploy" >&2
    else
      echo "ERROR: automatic restore of ${current} failed; use --rollback after inspection" >&2
    fi
  fi
  exit 1
fi

write_remote_revision "$candidate" "$current"
echo "deployed revision=${candidate} elapsed=$(elapsed_since "$START_MS")"
