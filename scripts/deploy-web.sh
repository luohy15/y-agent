#!/usr/bin/env bash
# Local Web deployment from the default node to the control-plane nginx static site (todo 5103).
# Builds web/dist in the clean canonical checkout, syncs shared assets and a staged
# release over multiplexed SSH/rsync, atomically switches /opt/y-agent/web/current,
# syncs and validates the nginx config (waiting for reloaded workers to take over),
# runs local content/API checks, invalidates CloudFront, and restores the previous
# release/config on failure.
#
# Target defaults come from the repo .env CONTROL_PLANE_* values; explicit target
# flags override them.
#
# Usage:
#   scripts/deploy-web.sh [target options]
#   scripts/deploy-web.sh [target options] --rollback
#   scripts/deploy-web.sh --build-only

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
ENV_FILE="${WEB_DEPLOY_ENV_FILE:-${ROOT}/.env}"
WEB_ROOT="/opt/y-agent/web"
WEB_ASSETS="${WEB_ROOT}/assets"
WEB_RELEASES="${WEB_ROOT}/releases"
WEB_CURRENT="${WEB_ROOT}/current"
NGINX_CONF="/etc/nginx/conf.d/y-agent-api.conf"
DIST="${ROOT}/web/dist"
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
BUILD_ONLY=0
BUILD_MANIFEST_FILE=""
CACHE_DIR="${WEB_DEPLOY_CACHE_DIR:-${ROOT}/web/.cache/web-dist}"
CACHE_KEY=""
REMOTE_TMP_ID=""
DEPLOY_SUCCEEDED=0
PHASE_START_MS=0
TOTAL_START_MS=0

usage() {
  cat >&2 <<'EOF'
Usage: scripts/deploy-web.sh [target options] [--rollback] [--build-only]
Target options (defaults read from repo .env CONTROL_PLANE_* when omitted):
  --ssh ALIAS       use an ssh config alias
  --host HOST       control-plane host or user@host
  --user USER       ssh user for --host (default: roy)
  --key PATH        ssh private key for --host
  --port PORT       ssh port for --host (default: 22)
Modes:
  --rollback        switch /opt/y-agent/web/current and release state back to the
                    previous release, verify it on the control plane, and invalidate
  --build-only      validate inputs, resolve dependencies, build or restore the cached
                    web/dist, emit the asset manifest summary, and exit before any
                    SSH/nginx/CloudFront step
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

require_value() {
  local name="$1" value="$2"
  if [ -z "$value" ]; then
    echo "ERROR: ${name} is required (set it in ${ENV_FILE} or the environment)" >&2
    exit 1
  fi
}

format_ms() {
  local ms="$1"
  printf '%d.%03ds (%dms)' $((ms / 1000)) $((ms % 1000)) "$ms"
}

phase_start() {
  PHASE_START_MS="$(date +%s%3N)"
}

phase_done() {
  local name="$1" now
  now="$(date +%s%3N)"
  printf 'phase %-10s elapsed=%s\n' "$name" "$(format_ms $((now - PHASE_START_MS)))"
  PHASE_START_MS="$now"
}

file_digest() {
  local path="$1"
  if [ -f "$path" ]; then
    sha256sum "$path" | awk '{print $1}'
  else
    printf 'absent'
  fi
}

deps_digest() {
  {
    sha256sum "${ROOT}/web/package.json" | awk '{print $1}'
    sha256sum "${ROOT}/web/package-lock.json" | awk '{print $1}'
  } | sha256sum | awk '{print $1}'
}

handle_deps() {
  local lock="${ROOT}/web/node_modules/.y-install-lock" digest actual=""
  digest="$(deps_digest)"
  if [ -f "$lock" ]; then
    actual="$(tr -d '\r\n' < "$lock")"
  fi
  if [ "$actual" = "$digest" ] && [ -f "${ROOT}/web/node_modules/.bin/vite" ]; then
    printf 'deps=skip\n'
    return 0
  fi
  printf 'deps=install\n'
  (
    cd "$ROOT"
    npm install --prefix web --no-audit --no-fund
  )
  local tmp="${lock}.tmp.$$"
  printf '%s\n' "$digest" > "$tmp"
  mv "$tmp" "$lock"
}

generate_manifest() {
  local assets_dir="$1" out="$2"
  local -a rels=() hashes=() sizes=()
  local i
  : > "$out"
  if [ ! -d "$assets_dir" ]; then
    return 0
  fi
  mapfile -t rels < <(cd "$assets_dir" && find . -type f -printf '%P\n' | LC_ALL=C sort)
  if [ "${#rels[@]}" -eq 0 ]; then
    return 0
  fi
  mapfile -t hashes < <(cd "$assets_dir" && sha256sum -- "${rels[@]}" | awk '{print $1}')
  mapfile -t sizes < <(cd "$assets_dir" && stat -c '%s' -- "${rels[@]}")
  for i in "${!rels[@]}"; do
    printf '%s %s %s\n' "${hashes[$i]}" "${sizes[$i]}" "${rels[$i]}"
  done > "$out"
}

compute_cache_key() {
  local candidate="$1" web_tree sdk_tree env_lines
  web_tree="$(git -C "$ROOT" rev-parse "${candidate}:web")"
  sdk_tree="$(git -C "$ROOT" rev-parse "${candidate}:cli/src/yagent/sdk")"
  env_lines="$(
    {
      env | grep -E '^VITE_' | grep -Ev '^VITE_(GOOGLE_CLIENT_ID|GA_MEASUREMENT_ID)=' || true
      printf 'VITE_GOOGLE_CLIENT_ID=%s\n' "$GOOGLE_CLIENT_ID_VALUE"
      printf 'VITE_GA_MEASUREMENT_ID=%s\n' "$GA_MEASUREMENT_VALUE"
    } | LC_ALL=C sort
  )"
  {
    printf 'web_tree=%s\n' "$web_tree"
    printf 'sdk_tree=%s\n' "$sdk_tree"
    printf 'web_env=%s\n' "$(file_digest "${ROOT}/web/.env")"
    printf 'web_env_local=%s\n' "$(file_digest "${ROOT}/web/.env.local")"
    printf 'web_env_production=%s\n' "$(file_digest "${ROOT}/web/.env.production")"
    printf 'web_env_production_local=%s\n' "$(file_digest "${ROOT}/web/.env.production.local")"
    printf 'vite_env=%s\n' "$(printf '%s\n' "$env_lines" | sha256sum | awk '{print $1}')"
    printf 'node=%s\n' "$(node --version)"
  } | sha256sum | awk '{print $1}'
}

cache_entry_valid() {
  local entry="$1" index_sha expected_index tmp_manifest
  [ -d "${entry}/dist" ] || return 1
  [ -f "${entry}/dist/index.html" ] || return 1
  [ -f "${entry}/manifest" ] || return 1
  [ -f "${entry}/index.sha256" ] || return 1
  if grep -q '%VITE_' "${entry}/dist/index.html"; then
    return 1
  fi
  index_sha="$(sha256sum "${entry}/dist/index.html" | awk '{print $1}')"
  expected_index="$(tr -d '\r\n' < "${entry}/index.sha256")"
  if [ "$index_sha" != "$expected_index" ]; then
    return 1
  fi
  tmp_manifest="$(mktemp)"
  generate_manifest "${entry}/dist/assets" "$tmp_manifest"
  if ! cmp -s "$tmp_manifest" "${entry}/manifest"; then
    rm -f "$tmp_manifest"
    return 1
  fi
  rm -f "$tmp_manifest"
  return 0
}

write_cache_entry() {
  local entry="$1" tmp
  mkdir -p "$CACHE_DIR"
  tmp="$(mktemp -d "${CACHE_DIR}/.tmp-${CACHE_KEY}.XXXXXX")"
  cp -a "$DIST" "${tmp}/dist"
  cp "$BUILD_MANIFEST_FILE" "${tmp}/manifest"
  printf '%s\n' "$INDEX_SHA" > "${tmp}/index.sha256"
  rm -rf -- "$entry"
  mv "$tmp" "$entry"
}

prune_cache() {
  local active="$1" dir
  [ -d "$CACHE_DIR" ] || return 0
  while IFS= read -r dir; do
    [ -n "$dir" ] || continue
    if [ "$dir" = "${CACHE_DIR}/${active}" ]; then
      continue
    fi
    rm -rf -- "$dir"
  done < <(
    find "$CACHE_DIR" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -printf '%T@ %p\n' \
      | LC_ALL=C sort -rn \
      | awk 'NR>3 { sub(/^[0-9.]+ /, ""); print }'
  )
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ssh) [ $# -ge 2 ] || usage; SSH_ALIAS="$2"; shift 2 ;;
    --host) [ $# -ge 2 ] || usage; TARGET_HOST="$2"; shift 2 ;;
    --user) [ $# -ge 2 ] || usage; TARGET_USER="$2"; shift 2 ;;
    --key) [ $# -ge 2 ] || usage; SSH_KEY="$2"; shift 2 ;;
    --port) [ $# -ge 2 ] || usage; SSH_PORT="$2"; PORT_SET=1; shift 2 ;;
    --rollback) ROLLBACK=1; shift ;;
    --build-only) BUILD_ONLY=1; shift ;;
    -h|--help) usage ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage ;;
  esac
done

if [ "$ROLLBACK" -eq 1 ] && [ "$BUILD_ONLY" -eq 1 ]; then
  echo "ERROR: --rollback cannot be combined with --build-only" >&2
  exit 1
fi
if [ "$BUILD_ONLY" -eq 0 ]; then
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

  CF_DISTRIBUTION_ID="$(env_get CLOUDFRONT_DISTRIBUTION_ID)"
  CF_DISTRIBUTION_ID="${CF_DISTRIBUTION_ID:-${CLOUDFRONT_DISTRIBUTION_ID:-}}"
  require_value "CLOUDFRONT_DISTRIBUTION_ID" "$CF_DISTRIBUTION_ID"
fi

CANDIDATE=""
GOOGLE_CLIENT_ID_VALUE=""
GA_MEASUREMENT_VALUE=""
if [ "$ROLLBACK" -eq 0 ]; then
  if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
    echo "ERROR: node and npm are required on the deploy host" >&2
    exit 1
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
  CANDIDATE="$(git -C "$ROOT" rev-parse HEAD)"
  if [[ ! "$CANDIDATE" =~ ^[0-9a-f]{40}$ ]]; then
    echo "ERROR: invalid candidate SHA: ${CANDIDATE}" >&2
    exit 1
  fi
  GOOGLE_CLIENT_ID_VALUE="$(env_get GOOGLE_CLIENT_ID)"
  GOOGLE_CLIENT_ID_VALUE="${GOOGLE_CLIENT_ID_VALUE:-${GOOGLE_CLIENT_ID:-}}"
  require_value "GOOGLE_CLIENT_ID" "$GOOGLE_CLIENT_ID_VALUE"
  GA_MEASUREMENT_VALUE="$(env_get VITE_GA_MEASUREMENT_ID)"
  if [ -z "$GA_MEASUREMENT_VALUE" ]; then
    GA_MEASUREMENT_VALUE="$(env_get GA_MEASUREMENT_ID)"
  fi
  GA_MEASUREMENT_VALUE="${GA_MEASUREMENT_VALUE:-${VITE_GA_MEASUREMENT_ID:-${GA_MEASUREMENT_ID:-}}}"
  require_value "GA_MEASUREMENT_ID/VITE_GA_MEASUREMENT_ID" "$GA_MEASUREMENT_VALUE"
  if [ "$BUILD_ONLY" -eq 0 ] && [ ! -f "${ROOT}/scripts/nginx-y-agent-api.conf" ]; then
    echo "ERROR: missing ${ROOT}/scripts/nginx-y-agent-api.conf" >&2
    exit 1
  fi
fi

cleanup_ssh_mux() {
  if [ -n "${SSH_TARGET:-}" ] && [ -n "${SSH_MUX_DIR:-}" ]; then
    ssh -O exit "${SSH_OPTS[@]}" "$SSH_TARGET" >/dev/null 2>&1 || true
  fi
  if [ -n "${SSH_MUX_DIR:-}" ] && [ -d "$SSH_MUX_DIR" ]; then
    rm -rf -- "$SSH_MUX_DIR"
  fi
}

if [ "$BUILD_ONLY" -eq 0 ]; then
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
SSH_MUX_DIR="$(mktemp -d /tmp/y-agent-web-ssh.XXXXXX)"
SSH_OPTS+=(-o ControlMaster=auto -o "ControlPath=${SSH_MUX_DIR}/cm-%C" -o ControlPersist=60)
REMOTE_SCRIPT="${SSH_MUX_DIR}/remote.sh"
printf -v RSYNC_RSH '%q ' ssh "${SSH_OPTS[@]}"
RSYNC_RSH="${RSYNC_RSH% }"

ssh_run() {
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}

remote_run() {
  ssh_run "bash -s -- $*" < "$REMOTE_SCRIPT"
}

cat > "$REMOTE_SCRIPT" <<'REMOTE'
set -euo pipefail

web_root="/opt/y-agent/web"
assets_dir="${web_root}/assets"
releases_dir="${web_root}/releases"
current_link="${web_root}/current"
nginx_conf="/etc/nginx/conf.d/y-agent-api.conf"
mode="${1:-}"

read_file() {
  if [ -f "$1" ]; then
    tr -d '\r\n' < "$1"
  fi
}

write_file() {
  local path="$1" content="$2" tmp="${1}.tmp.$$"
  printf '%s\n' "$content" > "$tmp"
  chmod 0644 "$tmp"
  mv "$tmp" "$path"
}

validate_id() {
  local id="$1"
  case "$id" in
    ''|*[!A-Za-z0-9._-]*) echo "ERROR: invalid release id: ${id}" >&2; return 1 ;;
  esac
}

verify_release() {
  local release_dir="$1" expected_index_sha="$2" manifest_path="$3"
  local actual_index="" count=0 bytes=0 hash size path file i
  local -a m_hashes=() m_sizes=() m_paths=() files=() actual_sizes=() actual_hashes=()
  local sizes_out hashes_out line
  if [ ! -d "$release_dir" ]; then
    echo "ERROR: missing staged release directory ${release_dir}" >&2
    return 1
  fi
  if [ ! -f "${release_dir}/index.html" ]; then
    echo "ERROR: staged release has no index.html" >&2
    return 1
  fi
  if [ -e "${release_dir}/assets" ]; then
    echo "ERROR: staged release must not contain shared assets/" >&2
    return 1
  fi
  actual_index="$(sha256sum "${release_dir}/index.html" | awk '{print $1}')"
  if [ "$actual_index" != "$expected_index_sha" ]; then
    echo "ERROR: staged index.html sha256 mismatch: expected ${expected_index_sha}, got ${actual_index}" >&2
    return 1
  fi
  if [ ! -f "$manifest_path" ]; then
    echo "ERROR: missing asset manifest ${manifest_path}" >&2
    return 1
  fi
  while IFS=' ' read -r hash size path; do
    [ -n "${path:-}" ] || continue
    file="${assets_dir}/${path}"
    if [ ! -f "$file" ]; then
      echo "ERROR: missing shared asset ${path}" >&2
      return 1
    fi
    m_hashes+=("$hash")
    m_sizes+=("$size")
    m_paths+=("$path")
    files+=("$file")
  done < "$manifest_path"
  if [ "${#files[@]}" -gt 0 ]; then
    if ! sizes_out="$(stat -c '%s' -- "${files[@]}")"; then
      echo "ERROR: failed to stat shared assets" >&2
      return 1
    fi
    if ! hashes_out="$(sha256sum -- "${files[@]}")"; then
      echo "ERROR: failed to hash shared assets" >&2
      return 1
    fi
    mapfile -t actual_sizes <<< "$sizes_out"
    mapfile -t actual_hashes <<< "$hashes_out"
  fi
  for i in "${!m_paths[@]}"; do
    path="${m_paths[$i]}"
    size="${m_sizes[$i]}"
    hash="${m_hashes[$i]}"
    line="${actual_hashes[$i]:-}"
    line="${line%% *}"
    if [ "${actual_sizes[$i]:-}" != "$size" ]; then
      echo "ERROR: asset size mismatch for ${path}: expected ${size}, got ${actual_sizes[$i]:-}" >&2
      return 1
    fi
    if [ "$line" != "$hash" ]; then
      echo "ERROR: asset sha256 mismatch for ${path}" >&2
      return 1
    fi
    count=$((count + 1))
    bytes=$((bytes + size))
  done
  printf 'verified index_sha=%s assets=%d bytes=%d\n' "$actual_index" "$count" "$bytes"
}

nginx_worker_pids() {
  pgrep -f '^nginx: worker process' 2>/dev/null | sort -n | tr '\n' ' ' | sed 's/^ *//; s/ *$//' || true
}

# `systemctl reload nginx` returns before the master has finished replacing its
# workers, so an immediate request can still hit a worker running the previous
# config. Wait (bounded) until every old worker has exited or is shutting down
# and at least one replacement worker is running.
wait_for_nginx_reload() {
  local old_pids="$1" timeout_s="${2:-10}" deadline now pid title workers new_workers old_pid old_active
  deadline=$(( $(date +%s) + timeout_s ))
  while :; do
    workers="$(nginx_worker_pids)"
    new_workers=0
    for pid in $workers; do
      case " ${old_pids} " in
        *" ${pid} "*) ;;
        *) new_workers=$((new_workers + 1)) ;;
      esac
    done
    old_active=0
    for old_pid in $old_pids; do
      if [ ! -r "/proc/${old_pid}/cmdline" ]; then
        continue
      fi
      title="$(tr '\0' ' ' < "/proc/${old_pid}/cmdline" 2>/dev/null || true)"
      if [ -z "$title" ]; then
        continue
      fi
      case "$title" in
        *"is shutting down"*) ;;
        *) old_active=1 ;;
      esac
    done
    if [ "$new_workers" -gt 0 ] && [ "$old_active" -eq 0 ]; then
      return 0
    fi
    now="$(date +%s)"
    if [ "$now" -ge "$deadline" ]; then
      echo "ERROR: nginx reload did not stabilize within ${timeout_s}s (old_workers='${old_pids}' current_workers='$(printf '%s' "$workers" | tr '\n' ' ')')" >&2
      return 1
    fi
    sleep 0.1
  done
}

reload_nginx() {
  local old_pids
  old_pids="$(nginx_worker_pids)"
  if ! sudo -n systemctl reload nginx; then
    echo "ERROR: nginx reload failed" >&2
    return 1
  fi
  if ! wait_for_nginx_reload "$old_pids"; then
    echo "ERROR: nginx reload did not stabilize" >&2
    return 1
  fi
}

self_check() {
  local expected_index_sha="$1" tmp headers body asset_url
  tmp="$(mktemp -d)"
  headers="${tmp}/headers"
  body="${tmp}/body"
  if ! curl -fsS --max-time 10 -D "$headers" -o "$body" http://127.0.0.1:8080/; then
    echo "ERROR: 8080 / request failed" >&2
    rm -rf "$tmp"
    return 1
  fi
  if [ "$(sha256sum "$body" | awk '{print $1}')" != "$expected_index_sha" ]; then
    echo "ERROR: 8080 / index sha256 mismatch" >&2
    rm -rf "$tmp"
    return 1
  fi
  if ! grep -iq '^Cache-Control:.*public, max-age=0, must-revalidate' "$headers"; then
    echo "ERROR: 8080 / missing root Cache-Control header" >&2
    rm -rf "$tmp"
    return 1
  fi
  asset_url="$(grep -oE '/assets/[A-Za-z0-9._-]+\.(js|css)' "$body" | head -n 1 || true)"
  if [ -z "$asset_url" ]; then
    echo "ERROR: no /assets/ reference found in index.html" >&2
    rm -rf "$tmp"
    return 1
  fi
  if ! curl -fsS --max-time 10 -D "$headers" -o /dev/null "http://127.0.0.1:8080${asset_url}"; then
    echo "ERROR: main asset ${asset_url} did not return 200" >&2
    rm -rf "$tmp"
    return 1
  fi
  if ! grep -iq '^Cache-Control:.*public, max-age=31536000, immutable' "$headers"; then
    echo "ERROR: main asset ${asset_url} missing immutable Cache-Control header" >&2
    rm -rf "$tmp"
    return 1
  fi
  if ! curl -fsS --max-time 10 -o /dev/null http://127.0.0.1:8080/api/health; then
    echo "ERROR: /api/health did not return 200" >&2
    rm -rf "$tmp"
    return 1
  fi
  rm -rf "$tmp"
  return 0
}

prepare() {
  local id="$1"
  validate_id "$id"
  if [ ! -d "$web_root" ]; then
    echo "ERROR: ${web_root} is missing; run scripts/control-plane-install.sh install on the control plane first" >&2
    return 1
  fi
  if [ ! -w "$web_root" ]; then
    echo "ERROR: ${web_root} is not writable by $(id -un)" >&2
    return 1
  fi
  install -d -m 0755 "$releases_dir" "$assets_dir"
  rm -rf -- "${web_root}/.incoming-${id}"
  mkdir -p "${web_root}/.incoming-${id}"
}

verify() {
  local id="$1" index_sha="$2"
  validate_id "$id"
  verify_release "${releases_dir}/.tmp-${id}" "$index_sha" "${web_root}/.incoming-${id}/assets.manifest"
}

cleanup() {
  local id="$1"
  validate_id "$id" || return 0
  rm -rf -- "${releases_dir}/.tmp-${id}" "${web_root}/.incoming-${id}"
}

activate() {
  local id="$1" candidate="$2" index_sha="$3"
  validate_id "$id"
  local tmp_dir="${releases_dir}/.tmp-${id}"
  local final_dir="${releases_dir}/${id}"
  local incoming="${web_root}/.incoming-${id}"
  local manifest="${incoming}/assets.manifest"
  local incoming_conf="${incoming}/nginx-y-agent-api.conf"
  local old_link_target="" old_release="" old_rev="" old_prev_release="" old_prev_rev=""
  local conf_changed=0 conf_backup="${web_root}/.nginx-y-agent-api.conf.previous" conf_had_old=0
  local moved=0 switched=0

  if ! systemctl is-active --quiet nginx; then
    echo "ERROR: nginx is not active on the control plane" >&2
    return 1
  fi
  if [ -L "$current_link" ]; then
    old_link_target="$(readlink "$current_link")"
    old_release="$(basename "$old_link_target")"
  fi
  old_rev="$(read_file "${web_root}/REVISION")"
  old_prev_release="$(read_file "${web_root}/PREVIOUS")"
  old_prev_rev="$(read_file "${web_root}/REVISION_PREVIOUS")"

  restore_config() {
    if [ "$conf_changed" -ne 1 ]; then
      return 0
    fi
    local restore_ok=1
    if [ "$conf_had_old" -eq 1 ]; then
      if [ -f "$conf_backup" ]; then
        sudo -n install -m 0644 -o root -g root "$conf_backup" "$nginx_conf"
      else
        echo "ERROR: missing nginx config backup ${conf_backup}" >&2
        restore_ok=0
      fi
    else
      sudo -n rm -f "$nginx_conf"
    fi
    if [ "$restore_ok" -eq 1 ]; then
      if ! sudo -n nginx -t -q >/dev/null 2>&1; then
        echo "ERROR: restored nginx config failed validation" >&2
        restore_ok=0
      elif ! reload_nginx; then
        echo "ERROR: nginx reload after config restore failed" >&2
        restore_ok=0
      elif [ "$conf_had_old" -eq 1 ] && ! curl -fsS --max-time 10 -o /dev/null http://127.0.0.1:8080/api/health; then
        echo "ERROR: /api/health did not return 200 after config restore" >&2
        restore_ok=0
      fi
    fi
    rm -f "$conf_backup"
    conf_changed=0
    [ "$restore_ok" -eq 1 ]
  }

  restore_state() {
    if [ -n "$old_rev" ]; then write_file "${web_root}/REVISION" "$old_rev"; else rm -f "${web_root}/REVISION"; fi
    if [ -n "$old_prev_rev" ]; then write_file "${web_root}/REVISION_PREVIOUS" "$old_prev_rev"; else rm -f "${web_root}/REVISION_PREVIOUS"; fi
    if [ -n "$old_prev_release" ]; then write_file "${web_root}/PREVIOUS" "$old_prev_release"; else rm -f "${web_root}/PREVIOUS"; fi
  }

  restore_release() {
    if [ "$switched" -eq 1 ]; then
      if [ -n "$old_link_target" ]; then
        ln -s "$old_link_target" "${web_root}/.current.restore.$$"
        mv -Tf "${web_root}/.current.restore.$$" "$current_link"
      else
        rm -f "$current_link"
      fi
      switched=0
    fi
    if [ "$moved" -eq 1 ]; then
      rm -rf -- "$final_dir"
      moved=0
    fi
  }

  fail_activate() {
    restore_release
    if ! restore_config; then
      echo "ERROR: previous nginx config restore failed verification" >&2
    fi
    rm -rf -- "$tmp_dir" "$incoming"
    return 1
  }

  # Verify staged root files and shared assets before touching nginx or current.
  if ! verify_release "$tmp_dir" "$index_sha" "$manifest"; then
    fail_activate
    return 1
  fi
  if [ -e "$final_dir" ]; then
    echo "ERROR: release ${id} already exists" >&2
    fail_activate
    return 1
  fi

  # Sync and validate the nginx config; back up and restore on any failure.
  if [ ! -f "$incoming_conf" ]; then
    echo "ERROR: missing incoming nginx config ${incoming_conf}" >&2
    fail_activate
    return 1
  fi
  if [ -f "$nginx_conf" ]; then
    conf_had_old=1
    if cmp -s "$incoming_conf" "$nginx_conf"; then
      if ! sudo -n nginx -t -q; then
        echo "ERROR: nginx config test failed" >&2
        fail_activate
        return 1
      fi
    else
      if ! cp "$nginx_conf" "$conf_backup"; then
        echo "ERROR: could not back up ${nginx_conf}" >&2
        fail_activate
        return 1
      fi
      sudo -n install -m 0644 -o root -g root "$incoming_conf" "$nginx_conf"
      conf_changed=1
      if ! sudo -n nginx -t -q; then
        echo "ERROR: nginx config test failed; restoring previous config" >&2
        fail_activate
        return 1
      fi
      if ! reload_nginx; then
        echo "ERROR: nginx reload failed; restoring previous config" >&2
        fail_activate
        return 1
      fi
    fi
  else
    conf_had_old=0
    sudo -n install -m 0644 -o root -g root "$incoming_conf" "$nginx_conf"
    conf_changed=1
    if ! sudo -n nginx -t -q; then
      echo "ERROR: nginx config test failed; removing new config" >&2
      fail_activate
      return 1
    fi
    if ! reload_nginx; then
      echo "ERROR: nginx reload failed; removing new config" >&2
      fail_activate
      return 1
    fi
  fi

  # Move the verified staging directory into place, then switch current atomically.
  mv "$tmp_dir" "$final_dir"
  moved=1
  ln -s "releases/${id}" "${web_root}/.current.tmp.$$"
  mv -Tf "${web_root}/.current.tmp.$$" "$current_link"
  switched=1

  if ! self_check "$index_sha"; then
    echo "ERROR: post-switch self-check failed; restoring previous release and config" >&2
    fail_activate
    return 1
  fi

  if ! {
    write_file "${web_root}/REVISION_PREVIOUS" "$old_rev"
    write_file "${web_root}/PREVIOUS" "$old_release"
    write_file "${web_root}/REVISION" "$candidate"
  }; then
    echo "ERROR: failed to write release state files; restoring previous release and config" >&2
    restore_state
    fail_activate
    return 1
  fi

  rm -f "$conf_backup"
  rm -rf -- "$incoming"
  printf 'activated release=%s revision=%s previous_release=%s previous_revision=%s\n' \
    "$id" "$candidate" "$old_release" "$old_rev"
}

rollback() {
  if ! systemctl is-active --quiet nginx; then
    echo "ERROR: nginx is not active on the control plane" >&2
    return 1
  fi
  local previous_release previous_rev current_release current_rev old_link_target target_dir expected_index_sha
  previous_release="$(read_file "${web_root}/PREVIOUS")"
  previous_rev="$(read_file "${web_root}/REVISION_PREVIOUS")"
  current_rev="$(read_file "${web_root}/REVISION")"
  if [ -z "$previous_release" ]; then
    echo "ERROR: no previous release recorded" >&2
    return 1
  fi
  validate_id "$previous_release"
  if [ -z "$previous_rev" ]; then
    echo "ERROR: REVISION_PREVIOUS is empty" >&2
    return 1
  fi
  target_dir="${releases_dir}/${previous_release}"
  if [ ! -f "${target_dir}/index.html" ]; then
    echo "ERROR: previous release ${previous_release} is missing index.html" >&2
    return 1
  fi
  current_release=""
  old_link_target=""
  if [ -L "$current_link" ]; then
    old_link_target="$(readlink "$current_link")"
    current_release="$(basename "$old_link_target")"
  fi
  if [ "$previous_release" = "$current_release" ]; then
    echo "ERROR: previous release equals current release" >&2
    return 1
  fi
  expected_index_sha="$(sha256sum "${target_dir}/index.html" | awk '{print $1}')"

  ln -s "releases/${previous_release}" "${web_root}/.current.rollback.$$"
  mv -Tf "${web_root}/.current.rollback.$$" "$current_link"
  if ! self_check "$expected_index_sha"; then
    echo "ERROR: rollback self-check failed; restoring current release" >&2
    if [ -n "$old_link_target" ]; then
      ln -s "$old_link_target" "${web_root}/.current.restore.$$"
      mv -Tf "${web_root}/.current.restore.$$" "$current_link"
    else
      rm -f "$current_link"
    fi
    return 1
  fi
  if ! {
    write_file "${web_root}/REVISION" "$previous_rev"
    write_file "${web_root}/REVISION_PREVIOUS" "$current_rev"
    write_file "${web_root}/PREVIOUS" "$current_release"
  }; then
    echo "ERROR: failed to update release state files; restoring previous state" >&2
    write_file "${web_root}/REVISION" "$current_rev" || true
    write_file "${web_root}/REVISION_PREVIOUS" "$previous_rev" || true
    write_file "${web_root}/PREVIOUS" "$previous_release" || true
    if [ -n "$old_link_target" ]; then
      ln -s "$old_link_target" "${web_root}/.current.restore.$$"
      mv -Tf "${web_root}/.current.restore.$$" "$current_link" || true
    else
      rm -f "$current_link" || true
    fi
    return 1
  fi
  printf 'rolled back release=%s revision=%s previous_release=%s previous_revision=%s\n' \
    "$previous_release" "$previous_rev" "$current_release" "$current_rev"
}

state() {
  local current_release="" target=""
  if [ -L "$current_link" ]; then
    target="$(readlink "$current_link")"
    current_release="$(basename "$target")"
  fi
  printf 'release=%s\n' "$current_release"
  printf 'revision=%s\n' "$(read_file "${web_root}/REVISION")"
  printf 'previous_release=%s\n' "$(read_file "${web_root}/PREVIOUS")"
  printf 'revision_previous=%s\n' "$(read_file "${web_root}/REVISION_PREVIOUS")"
  printf 'nginx=%s\n' "$(systemctl is-active nginx 2>/dev/null || true)"
}

case "$mode" in
  prepare) prepare "${2:-}" ;;
  verify) verify "${2:-}" "${3:-}" ;;
  cleanup) cleanup "${2:-}" ;;
  activate) activate "${2:-}" "${3:-}" "${4:-}" ;;
  rollback) rollback ;;
  state) state ;;
  *) echo "ERROR: unknown remote mode: ${mode}" >&2; exit 1 ;;
esac
REMOTE

chmod 0700 "$REMOTE_SCRIPT"
fi

cleanup_all() {
  if [ -n "${BUILD_MANIFEST_FILE:-}" ] && [ -f "$BUILD_MANIFEST_FILE" ]; then
    rm -f -- "$BUILD_MANIFEST_FILE"
  fi
  if [ -n "${REMOTE_TMP_ID:-}" ] && [ "${DEPLOY_SUCCEEDED:-0}" -ne 1 ]; then
    remote_run "cleanup '${REMOTE_TMP_ID}'" >/dev/null 2>&1 || true
  fi
  cleanup_ssh_mux
}
trap cleanup_all EXIT

invalidate_cloudfront() {
  local invalidation_id=""
  phase_start
  echo "==> invalidate CloudFront distribution ${CF_DISTRIBUTION_ID}"
  if ! invalidation_id="$(aws cloudfront create-invalidation \
    --distribution-id "$CF_DISTRIBUTION_ID" \
    --paths "/*" \
    --no-cli-pager \
    --query 'Invalidation.Id' \
    --output text)"; then
    echo "ERROR: CloudFront invalidation failed" >&2
    exit 1
  fi
  invalidation_id="${invalidation_id//$'\r'/}"
  invalidation_id="${invalidation_id//$'\n'/}"
  printf 'invalidation_id=%s started_at=%s\n' "$invalidation_id" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  phase_done "invalidate"
}

TOTAL_START_MS="$(date +%s%3N)"
PHASE_START_MS="$TOTAL_START_MS"

if [ "$ROLLBACK" -eq 1 ]; then
  echo "==> rollback"
  remote_run "rollback"
  phase_done "rollback"
  invalidate_cloudfront
  TOTAL_END_MS="$(date +%s%3N)"
  printf 'rollback total elapsed=%s\n' "$(format_ms $((TOTAL_END_MS - TOTAL_START_MS)))"
  exit 0
fi

RELEASE_ID="${CANDIDATE:0:12}-$(date -u +%Y%m%dT%H%M%SZ)"
if [ "$BUILD_ONLY" -eq 0 ]; then
  REMOTE_TMP_ID="$RELEASE_ID"
fi

echo "==> build revision ${CANDIDATE} node $(node --version) npm $(npm --version)"
phase_start
handle_deps

CACHE_KEY="$(compute_cache_key "$CANDIDATE")"
printf 'cache_key=%s\n' "$CACHE_KEY"
CACHE_ENTRY="${CACHE_DIR}/${CACHE_KEY}"
if cache_entry_valid "$CACHE_ENTRY"; then
  printf 'cache=hit\n'
  rm -rf -- "$DIST"
  mkdir -p "$(dirname "$DIST")"
  cp -a "${CACHE_ENTRY}/dist" "$DIST"
  INDEX_SHA="$(tr -d '\r\n' < "${CACHE_ENTRY}/index.sha256")"
  ASSET_MANIFEST="$(cat "${CACHE_ENTRY}/manifest")"
else
  if [ -d "$CACHE_ENTRY" ]; then
    printf 'cache=invalid\n'
  else
    printf 'cache=miss\n'
  fi
  (
    cd "$ROOT"
    env VITE_GOOGLE_CLIENT_ID="$GOOGLE_CLIENT_ID_VALUE" \
      VITE_GA_MEASUREMENT_ID="$GA_MEASUREMENT_VALUE" \
      npm run build --prefix web
  )
  if [ ! -f "${DIST}/index.html" ]; then
    echo "ERROR: build failed - ${DIST}/index.html not found" >&2
    exit 1
  fi
  if grep -q '%VITE_' "${DIST}/index.html"; then
    echo "ERROR: built index.html still contains an unsubstituted Vite placeholder" >&2
    exit 1
  fi
  INDEX_SHA="$(sha256sum "${DIST}/index.html" | awk '{print $1}')"
  BUILD_MANIFEST_FILE="$(mktemp)"
  generate_manifest "${DIST}/assets" "$BUILD_MANIFEST_FILE"
  ASSET_MANIFEST="$(cat "$BUILD_MANIFEST_FILE")"
  write_cache_entry "$CACHE_ENTRY"
  rm -f -- "$BUILD_MANIFEST_FILE"
  BUILD_MANIFEST_FILE=""
fi
prune_cache "$CACHE_KEY"
ASSET_COUNT=0
ASSET_BYTES=0
if [ -n "$ASSET_MANIFEST" ]; then
  while IFS=' ' read -r _hash size _rel; do
    [ -n "${_rel:-}" ] || continue
    ASSET_COUNT=$((ASSET_COUNT + 1))
    ASSET_BYTES=$((ASSET_BYTES + size))
  done <<< "$ASSET_MANIFEST"
fi
printf 'release=%s index_sha=%s assets=%d bytes=%d\n' \
  "$RELEASE_ID" "$INDEX_SHA" "$ASSET_COUNT" "$ASSET_BYTES"
phase_done "build"

if [ "$BUILD_ONLY" -eq 1 ]; then
  TOTAL_END_MS="$(date +%s%3N)"
  printf 'build-only elapsed=%s\n' "$(format_ms $((TOTAL_END_MS - TOTAL_START_MS)))"
  exit 0
fi

echo "==> assets"
phase_start
remote_run "prepare '${RELEASE_ID}'"
rsync -az --chmod=F0644 -e "$RSYNC_RSH" \
  "${ROOT}/scripts/nginx-y-agent-api.conf" \
  "${SSH_TARGET}:${WEB_ROOT}/.incoming-${RELEASE_ID}/nginx-y-agent-api.conf"
printf '%s' "$ASSET_MANIFEST" | ssh_run "cat > '${WEB_ROOT}/.incoming-${RELEASE_ID}/assets.manifest'"
if [ -d "${DIST}/assets" ]; then
  # Shared hashed assets: never --delete, so historical chunks stay available.
  rsync -az --chmod=D0755,F0644 -e "$RSYNC_RSH" \
    "${DIST}/assets/" "${SSH_TARGET}:${WEB_ROOT}/assets/"
fi
phase_done "assets"

echo "==> stage"
phase_start
rsync -az --delete --exclude 'assets/' --chmod=D0755,F0644 -e "$RSYNC_RSH" \
  "${DIST}/" "${SSH_TARGET}:${WEB_RELEASES}/.tmp-${RELEASE_ID}/"
phase_done "stage"

echo "==> verify"
phase_start
remote_run "verify '${RELEASE_ID}' '${INDEX_SHA}'"
phase_done "verify"

echo "==> switch"
phase_start
remote_run "activate '${RELEASE_ID}' '${CANDIDATE}' '${INDEX_SHA}'"
DEPLOY_SUCCEEDED=1
phase_done "switch"

invalidate_cloudfront

TOTAL_END_MS="$(date +%s%3N)"
printf 'deployed release=%s revision=%s total elapsed=%s\n' \
  "$RELEASE_ID" "$CANDIDATE" "$(format_ms $((TOTAL_END_MS - TOTAL_START_MS)))"
