#!/usr/bin/env bash
# Restic yedekleme — config + SSD veri (repo SSD uzerinde, dongusal degil)
set -euo pipefail
case "${1:-}" in
  ""|--no-retention) ;;
  *) echo "Usage: $0 [--no-retention]" >&2; exit 2 ;;
esac
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/stack-health.sh
source "$SCRIPT_DIR/../lib/stack-health.sh"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[restic] HATA: .env dotenv parser hatasi" >&2; exit 1; }
ENABLE_RESTIC="${ENABLE_RESTIC:-true}"
RESTIC_PASSWORD="${RESTIC_PASSWORD:-}"
if is_ssd_root_mode; then
  RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-${REMOTE_DIR}/data/backups/restic}"
else
  RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-/mnt/ssd/pi-gateway-data/backups/restic}"
fi
# shellcheck source=../lib/images.sh
source "$SCRIPT_DIR/../lib/images.sh"
RESTIC_IMAGE="${RESTIC_IMAGE:-$(pg_compose_image restic || true)}"
[[ -n "$RESTIC_IMAGE" ]] || { echo "[restic] ERROR: restic image not found in compose/docker-compose.yml" >&2; exit 1; }
RESTIC_TIMEOUT_SEC="${RESTIC_TIMEOUT_SEC:-7200}"
RESTIC_CHOWN_TIMEOUT_SEC="${RESTIC_CHOWN_TIMEOUT_SEC:-120}"
log() { echo "[restic] $*"; }
fix_repo_ownership() {
  local owner="${PI_USER:-}"
  if [[ -z "$owner" || "$owner" == "root" ]]; then
    owner="$(stat -c '%U' "$REMOTE_DIR" 2>/dev/null || echo "${USER:-root}")"
  fi
  [[ -n "$owner" && "$owner" != "root" ]] || return 0
  if [[ "${EUID}" -eq 0 ]]; then
    timeout "$RESTIC_CHOWN_TIMEOUT_SEC" chown -R "${owner}:${owner}" "$REPO_HOST_PATH" 2>/dev/null \
      || log "WARN: chown timeout/atlandi ($RESTIC_CHOWN_TIMEOUT_SEC s)"
  else
    timeout "$RESTIC_CHOWN_TIMEOUT_SEC" sudo -n chown -R "${owner}:${owner}" "$REPO_HOST_PATH" 2>/dev/null \
      || log "WARN: chown timeout/atlandi ($RESTIC_CHOWN_TIMEOUT_SEC s)"
  fi
}
[[ "$ENABLE_RESTIC" == "true" ]] || { log "atlandi (ENABLE_RESTIC=false)"; exit 0; }
[[ -n "$RESTIC_PASSWORD" ]] || { log "HATA: RESTIC_PASSWORD .env icinde bos"; exit 1; }
if is_ssd_root_mode; then
  if ! root_on_ssd; then
    log "HATA: ssd-root modunda root SSD degil — yedek atlandi"
    exit 1
  fi
elif [[ -f /run/pi-gateway/storage-degraded ]] || ! mountpoint -q /mnt/ssd 2>/dev/null \
  || { declare -F ssd_mount_healthy >/dev/null 2>&1 && ! ssd_mount_healthy; }; then
  log "SSD mount yok veya degraded — yedek atlandi"
  exit 0
fi
DATA_ROOT="${REMOTE_DIR}/data"
if [[ -L "$DATA_ROOT" ]]; then
  DATA_ROOT="$(readlink -f "$DATA_ROOT")"
fi
REPO_HOST_PATH="$RESTIC_REPOSITORY"
if [[ -e "$REPO_HOST_PATH" && ! -d "$REPO_HOST_PATH" ]]; then
  log "HATA: Restic repository path klasor degil: $REPO_HOST_PATH"
  exit 1
fi
REPO_WAS_PRESENT=0
if [[ -d "$REPO_HOST_PATH" ]] && find "$REPO_HOST_PATH" -mindepth 1 -print -quit 2>/dev/null | grep -q .; then
  REPO_WAS_PRESENT=1
fi
mkdir -p "$REPO_HOST_PATH"
RECOVERY_STAGE="$(mktemp -d "${DATA_ROOT}/.recovery-stage.XXXXXX")"
trap 'rm -rf -- "$RECOVERY_STAGE"' EXIT
OPENBOT_BACKUP_DIR=/mnt/ssd/openbot-native/config/OpenBot
[[ -d "$OPENBOT_BACKUP_DIR" ]] || OPENBOT_BACKUP_DIR=/mnt/ssd/openbot/data/.config/OpenBot
if ! timeout 300 python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" stage "$REMOTE_DIR" \
  --stage "$RECOVERY_STAGE" --openbot "$OPENBOT_BACKUP_DIR"; then
  # shellcheck source=../lib/notify.sh
  source "$SCRIPT_DIR/../lib/notify.sh"
  notify_backup_fail "$(date -Iseconds)" "Application database staging failed" || true
  exit 1
fi
aliases="${ADGUARD_CLIENT_ALIASES_PATH:-/var/lib/pi-gateway/client-aliases.json}"
if [[ -r "$aliases" ]]; then
  install -m 600 "$aliases" "$RECOVERY_STAGE/client-aliases.json"
fi
run_restic() {
  local -a extra_mounts=()
  local cname="pi-gateway-restic-$$-${RANDOM}"
  local rc=0
  if [[ "${1:-}" == backup ]]; then
    extra_mounts+=(-v "${RECOVERY_STAGE}:/backup/recovery:ro")
    while IFS= read -r relative; do
      extra_mounts+=(-v "${RECOVERY_STAGE}/${relative}:/backup/${relative}:ro")
    done <"$RECOVERY_STAGE/sqlite-manifest.txt"
  fi
  if [[ -f "${REMOTE_DIR}/.env" ]]; then
    extra_mounts+=(-v "${REMOTE_DIR}/.env:/backup/env/.env:ro")
  fi
  if [[ -d /mnt/ssd/openbot-native/config/OpenBot ]]; then
    extra_mounts+=(-v "/mnt/ssd/openbot-native/config/OpenBot:/backup/openbot:ro")
  elif [[ -d /mnt/ssd/openbot/data/.config/OpenBot ]]; then
    extra_mounts+=(-v "/mnt/ssd/openbot/data/.config/OpenBot:/backup/openbot:ro")
  fi
  if [[ -d /mnt/ssd/openbot-native/fleet ]]; then
    extra_mounts+=(-v "/mnt/ssd/openbot-native/fleet:/backup/openbot-fleet:ro")
  fi
  if [[ -f /mnt/ssd/openbot/zai.env ]]; then
    extra_mounts+=(-v "/mnt/ssd/openbot/zai.env:/backup/openbot-env/zai.env:ro")
  fi
  if [[ -f /mnt/ssd/openbot/tavily.env ]]; then
    extra_mounts+=(-v "/mnt/ssd/openbot/tavily.env:/backup/openbot-env/tavily.env:ro")
  fi
  timeout "$RESTIC_TIMEOUT_SEC" docker run --rm --name "$cname" --network none \
    -e RESTIC_PASSWORD \
    -e RESTIC_REPOSITORY=local:/repo \
    -v "${REPO_HOST_PATH}:/repo" \
    -v "${REMOTE_DIR}/config:/backup/config:ro" \
    -v "${REMOTE_DIR}/compose:/backup/compose:ro" \
    -v "${DATA_ROOT}:/backup/data:ro" \
    ${extra_mounts[@]+"${extra_mounts[@]}"} \
    "$RESTIC_IMAGE" "$@" || rc=$?
  if [[ "$rc" -eq 124 || "$rc" -eq 137 ]]; then
    docker rm -f "$cname" >/dev/null 2>&1 || true
  fi
  return "$rc"
}
export RESTIC_PASSWORD
if ! run_restic snapshots >/dev/null 2>&1; then
  if [[ "$REPO_WAS_PRESENT" -eq 1 ]]; then
    log "ERROR: existing Restic repository unavailable; automatic repair refused"
    # shellcheck source=../lib/notify.sh
    source "$SCRIPT_DIR/../lib/notify.sh"
    notify_backup_fail "$(date -Iseconds)" "Existing Restic repository unavailable" || true
    exit 1
  else
    log "Repo olusturuluyor: $REPO_HOST_PATH"
    run_restic init
  fi
fi
RESTIC_BACKUP_HOST="${RESTIC_BACKUP_HOST:-${PI_HOSTNAME:-$(hostname -s)}}"
STAMP="$(date -Iseconds)"
log "Yedek basliyor ($STAMP)"
do_backup() {
  local extra_excludes=()
  local extra_paths=()
  local relative
  extra_paths+=(/backup/recovery/sqlite-manifest.txt)
  [[ ! -f "$RECOVERY_STAGE/client-aliases.json" ]] || extra_paths+=(/backup/recovery/client-aliases.json)
  while IFS= read -r relative; do
    extra_excludes+=(--exclude "/backup/${relative}-wal" --exclude "/backup/${relative}-shm"
      --exclude "/backup/${relative}-journal")
  done <"$RECOVERY_STAGE/sqlite-manifest.txt"
  local data_norm="${DATA_ROOT%/}"
  local repo_norm="${REPO_HOST_PATH%/}"
  if [[ "$repo_norm" == "${data_norm}/"* ]]; then
    local rel="${repo_norm#"${data_norm}/"}"
    extra_excludes+=(--exclude "/backup/data/${rel}")
  fi
  if [[ -f "${REMOTE_DIR}/.env" ]]; then
    extra_paths+=(/backup/env/.env)
  fi
  if [[ -d /mnt/ssd/openbot-native/config/OpenBot || -d /mnt/ssd/openbot/data/.config/OpenBot ]]; then
    extra_paths+=(/backup/openbot)
    extra_excludes+=(
      --exclude '/backup/openbot/Partitions/**'
      --exclude '/backup/openbot/Cache/**'
      --exclude '/backup/openbot/Code Cache/**'
      --exclude '/backup/openbot/GPUCache/**'
      --exclude '/backup/openbot/GPUPersistentCache/**'
      --exclude '/backup/openbot/DawnGraphiteCache/**'
      --exclude '/backup/openbot/DawnWebGPUCache/**'
      --exclude '/backup/openbot/Crashpad/**'
      --exclude '/backup/openbot/logs/**'
      --exclude '/backup/openbot/blob_storage/**'
      --exclude '/backup/openbot/provider-runtimes/**'
    )
  fi
  if [[ -d /mnt/ssd/openbot-native/fleet ]]; then
    extra_paths+=(/backup/openbot-fleet)
  fi
  if [[ -f /mnt/ssd/openbot/zai.env || -f /mnt/ssd/openbot/tavily.env ]]; then
    extra_paths+=(/backup/openbot-env)
  fi
  run_restic backup \
    /backup/config \
    /backup/compose \
    /backup/data \
    ${extra_paths[@]+"${extra_paths[@]}"} \
    --tag "pi-gateway" \
    --host "$RESTIC_BACKUP_HOST" \
    --exclude '/backup/data/backups/restic' \
    --exclude '/backup/data/backups/openbot-docker-config-*.tar.gz' \
    --exclude '/backup/data/backups/openbot_pre_6fleet_*' \
    --exclude '/backup/data/.recovery-stage.*' \
    "${extra_excludes[@]}" \
    --exclude '/backup/data/**/work/data' \
    --exclude '/backup/data/victoriametrics/flock.lock' \
    --exclude '/backup/data/victoriametrics/tmp/**' \
    --exclude '*.tmp'
}
if do_backup; then
  :
else
  backup_rc=$?
  log "ERROR: backup exited $backup_rc; repository repair and retention skipped"
  # shellcheck source=../lib/notify.sh
  source "$SCRIPT_DIR/../lib/notify.sh"
  notify_backup_fail "$STAMP" "Restic backup exit status: $backup_rc (3 means incomplete snapshot)" || true
  exit "$backup_rc"
fi
if [[ "${1:-}" != --no-retention ]] && ! run_restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune; then
  log "WARN: retention failed; the new snapshot was written; no automatic repair"
fi
run_restic snapshots --group-by "" --latest 1
fix_repo_ownership
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
if [[ "${NOTIFY_BACKUP_OK:-false}" == "true" ]]; then
  notify_backup_ok "$STAMP" || true
else
  # Clear any prior backup failure state silently so recovery is recorded
  notify_state_clear "restic-fail" 2>/dev/null || true
fi
if [[ "${1:-}" != --no-retention && -x "$SCRIPT_DIR/restic-offsite-copy.sh" ]]; then
  if ! bash "$SCRIPT_DIR/restic-offsite-copy.sh"; then
    log "WARN: offsite copy basarisiz (local backup OK)"
  fi
fi
log "Tamamlandi"
