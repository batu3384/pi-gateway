#!/usr/bin/env bash
# Restic yedekleme — config + SSD veri (repo SSD uzerinde, dongusal degil)
set -euo pipefail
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
RESTIC_REINIT_MARKER="${RESTIC_REINIT_MARKER:-/var/lib/pi-gateway/restic-reinit}"
RESTIC_ALLOW_REINIT="${RESTIC_ALLOW_REINIT:-false}"
log() { echo "[restic] $*"; }
fix_repo_ownership() {
  local owner="${PI_USER:-}"
  if [[ -z "$owner" || "$owner" == "root" ]]; then
    owner="$(stat -c '%U' "$REMOTE_DIR" 2>/dev/null || echo "${USER:-root}")"
  fi
  [[ -n "$owner" && "$owner" != "root" ]] || return 0
  if [[ "$(id -u)" -eq 0 ]]; then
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
run_restic() {
  local -a extra_mounts=()
  local cname="pi-gateway-restic-$$-${RANDOM}"
  local rc=0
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
    # Yarim kalan onceki kosudan bayat kilit kaldiysa once unlock dene
    run_restic unlock >/dev/null 2>&1 || true
    if ! run_restic snapshots >/dev/null 2>&1; then
      log "HATA: mevcut Restic repo okunamiyor — init reddedildi; repair/recovery gerekli"
      # shellcheck source=../lib/notify.sh
      source "$SCRIPT_DIR/../lib/notify.sh"
      notify_backup_fail "$(date -Iseconds)" "existing Restic repo unavailable; init refused" || true
      exit 1
    fi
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
    "${extra_excludes[@]}" \
    --exclude '/backup/data/**/work/data' \
    --exclude '/backup/data/victoriametrics/flock.lock' \
    --exclude '/backup/data/victoriametrics/tmp/**' \
    --exclude '*.tmp'
}
REINIT_DONE=0
if ! do_backup; then
  log "WARN: backup fail — restic repair snapshots deneniyor"
  run_restic unlock 2>/dev/null || true
  run_restic repair snapshots 2>/dev/null || true
  run_restic repair index 2>/dev/null || true
  run_restic prune 2>/dev/null || true
  fix_repo_ownership
  if ! do_backup; then
    if [[ "$RESTIC_ALLOW_REINIT" != "true" ]]; then
      log "HATA: Restic repo kurtarilamadi — otomatik reinit kapali (RESTIC_ALLOW_REINIT=true ile bilincli kurtarma)"
      # shellcheck source=../lib/notify.sh
      source "$SCRIPT_DIR/../lib/notify.sh"
      notify_backup_fail "$STAMP" "Restic repair failed; automatic reinit disabled" || true
      exit 1
    fi
    log "WARN: repo kurtarilamadi — yedek klasoru yeniden init (GECMIS KORUNUR: .corrupt.*)"
    bak="${REPO_HOST_PATH}.corrupt.$(date +%Y%m%d%H%M%S)"
    mv "$REPO_HOST_PATH" "$bak" 2>/dev/null || true
    mkdir -p "$REPO_HOST_PATH"
    run_restic init
    REINIT_DONE=1
    mkdir -p "$(dirname "$RESTIC_REINIT_MARKER")" 2>/dev/null \
      || sudo mkdir -p "$(dirname "$RESTIC_REINIT_MARKER")" 2>/dev/null || true
    {
      echo "ts=$STAMP"
      echo "bak=$bak"
    } | tee "$RESTIC_REINIT_MARKER" >/dev/null 2>&1 \
      || echo "ts=$STAMP" | sudo tee "$RESTIC_REINIT_MARKER" >/dev/null
    do_backup || {
      log "HATA: fresh init sonrasi backup basarisiz"
      # shellcheck source=../lib/notify.sh
      source "$SCRIPT_DIR/../lib/notify.sh"
      notify_backup_fail "$STAMP" "fresh init sonrasi backup basarisiz" || true
      exit 1
    }
  fi
fi
if ! run_restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune; then
  log "WARN: forget/prune basarisiz — repair packs/index deneniyor"
  run_restic repair packs 2>/dev/null || true
  run_restic repair index 2>/dev/null || true
  run_restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune \
    || log "WARN: prune hala basarisiz — snapshot alindi"
fi
run_restic snapshots --group-by "" --latest 1
fix_repo_ownership
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
if [[ "$REINIT_DONE" -eq 1 ]]; then
  notify_backup_fail "$STAMP" "restic repo reinit — eski snapshot'lar ${bak:-.corrupt.*}; Mac backup-pull --delete REDDEDILIR (marker)" || true
  log "Tamamlandi (REINIT — notify fail, exit 1)"
  exit 1
fi
if [[ "${NOTIFY_BACKUP_OK:-false}" == "true" ]]; then
  notify_backup_ok "$STAMP" || true
else
  # Clear any prior backup failure state silently so recovery is recorded
  notify_state_clear "restic-fail" 2>/dev/null || true
fi
if [[ -x "$SCRIPT_DIR/restic-offsite-copy.sh" ]]; then
  if ! bash "$SCRIPT_DIR/restic-offsite-copy.sh"; then
    log "WARN: offsite copy basarisiz (local backup OK)"
  fi
fi
log "Tamamlandi"
