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
ensure_runtime_dir
ssd_maintenance_lock || exit 1
if is_ssd_root_mode; then
  if ! root_on_ssd; then
    log "HATA: ssd-root modunda root SSD degil — yedek atlandi"
    exit 1
  fi
elif [[ -f /run/pi-gateway/storage-degraded ]] || ! mountpoint -q /mnt/ssd 2>/dev/null \
  || { declare -F ssd_mount_healthy >/dev/null 2>&1 && ! ssd_mount_healthy; }; then
  log "SSD mount yok veya degraded — yedek atlandi"
  exit 1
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
if [[ -d "$REPO_HOST_PATH" ]]; then
  first_entry="$(find "$REPO_HOST_PATH" -mindepth 1 -print -quit)" || exit 1
  if [[ -n "$first_entry" ]]; then REPO_WAS_PRESENT=1; fi
fi
mkdir -p "$REPO_HOST_PATH"
RECOVERY_STAGE="$(mktemp -d "${DATA_ROOT}/.recovery-stage.XXXXXX")"
trap 'rm -rf -- "$RECOVERY_STAGE"' EXIT
native="${OPENBOT_DATA_ROOT:-/mnt/ssd/openbot-native}"
OPENBOT_BACKUP_DIR="${OPENBOT_STATE_DIR:-$native/config/OpenBot}"
[[ -d "$OPENBOT_BACKUP_DIR" ]] || OPENBOT_BACKUP_DIR=/mnt/ssd/openbot/data/.config/OpenBot
aux_databases=(data/netalertx/db/app.db data/gatus/gatus.db data/grafana/grafana.db)
db_args=()
for db in "${aux_databases[@]}"; do
  db_args+=(--exclude "$db")
done
if [[ "${BACKUP_INCLUDE_DEVIN_SESSIONS:-true}" != true ]]; then
  db_args+=(--exclude openbot-devin/sessions.db)
fi
if systemctl is-enabled --quiet pi-personal-reminders.timer 2>/dev/null; then
  db_args+=(--require openbot-user/Shared/Data/personal-ops.db)
fi
[[ "${ENABLE_VAULTWARDEN:-false}" != true ]] || db_args+=(--require data/vaultwarden/db.sqlite3)
if [[ "${OPENBOT_JARVIS_AUTOMATION:-false}" == true || -d "$OPENBOT_BACKUP_DIR" ]]; then
  db_args+=(--require openbot/openbot.db)
fi
if [[ -d "$native" ]]; then
  db_args+=(--native "$native")
  for part in OpenBot OpenBot/Agents OpenBot/Shared fleet hermes devin-cli; do
    [[ ! -L "$native/$part" ]] || { log "Unexpected symlink: $part"; exit 1; }
  done
  if [[ "${OPENBOT_JARVIS_AUTOMATION:-false}" == true ]]; then
    [[ -d "$native/OpenBot/Agents" && -d "$native/OpenBot/Shared" ]] || {
      log "Native OpenBot agent or shared directory missing"
      exit 1
    }
  fi
  [[ ! -d "$native/fleet/spider/basvurular" ]] || db_args+=(--require openbot-fleet/spider/basvurular/spider.db)
  [[ ! -d "$native/OpenBot/Shared/Data" ]] || db_args+=(--require openbot-user/Shared/Data/agent-data.db)
  [[ ! -f "$native/OpenBot/Shared/Data/personal-intel.db" ]] || db_args+=(--require openbot-user/Shared/Data/personal-intel.db)
  if [[ "${BACKUP_INCLUDE_DEVIN_SESSIONS:-true}" == true && -f "$native/devin-cli/sessions.db" ]]; then
    db_args+=(--require openbot-devin/sessions.db)
  fi
fi
if ! timeout "${SQLITE_STAGE_TIMEOUT_SEC:-600}" python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" stage "$REMOTE_DIR" \
  --stage "$RECOVERY_STAGE" --openbot "$OPENBOT_BACKUP_DIR" "${db_args[@]}"; then
  # shellcheck source=../lib/notify.sh
  source "$SCRIPT_DIR/../lib/notify.sh"
  notify_backup_fail "$(date -Iseconds)" "Critical application database staging failed" || true
  exit 1
fi
aux_failed=0
aux_incomplete=0
aux_failed_list=()
stage_aux_db() {
  local rel="$1" required_flag="$2" src="${DATA_ROOT}/${1#data/}"
  [[ -f "$src" || "$required_flag" == "true" ]] || return 0
  if [[ ! -f "$src" ]]; then
    log "WARN: auxiliary DB missing: $rel"
    [[ "$required_flag" == "true" ]] && { aux_failed=1; aux_failed_list+=("$rel"); }
    return 0
  fi
  if [[ -r "$src" ]]; then
    if ! timeout "${SQLITE_BACKUP_TIMEOUT_SEC:-180}" python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" stage "$REMOTE_DIR" \
      --stage "$RECOVERY_STAGE" --only "$rel" --require "$rel" --append-manifest; then
      log "WARN: auxiliary DB stage failed: $rel (critical backup continues)"
      [[ "$required_flag" == "true" ]] && { aux_failed=1; aux_failed_list+=("$rel"); }
    fi
    return 0
  fi
  # Grafana DB (472:472 0640) cannot be read directly as PI_USER; stage via sudo online backup without loosening permissions.
  if [[ "${EUID}" -ne 0 ]] && sudo -n true 2>/dev/null; then
    local _owner="${PI_USER:-$(id -un)}"
    if timeout "${SQLITE_BACKUP_TIMEOUT_SEC:-180}" sudo -n python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" stage "$REMOTE_DIR" \
      --stage "$RECOVERY_STAGE" --only "$rel" --require "$rel" --append-manifest; then
      sudo -n chown -R "${_owner}:${_owner}" "${RECOVERY_STAGE}/data" 2>/dev/null || true
      chmod -R u+rwX,go-rwx "${RECOVERY_STAGE}/data" 2>/dev/null || true
      return 0
    fi
  fi
  log "WARN: auxiliary DB unreadable/failed: $rel (critical backup continues)"
  [[ "$required_flag" == "true" ]] && { aux_failed=1; aux_failed_list+=("$rel"); }
  return 0
}
stage_aux_db "data/netalertx/db/app.db" "$([[ "${ENABLE_NETALERTX:-false}" == "true" ]] && echo true || echo false)"
stage_aux_db "data/gatus/gatus.db" "$([[ "${ENABLE_GATUS:-true}" == "true" ]] && echo true || echo false)"
stage_aux_db "data/grafana/grafana.db" "$([[ "${ENABLE_GRAFANA:-false}" == "true" ]] && echo true || echo false)"
# Only the verified database is mounted; the state directory also contains private runtime files.
state_dir="$(dirname "${PI_GATEWAY_STATE_JSON:-/var/lib/pi-gateway/state.json}")"
inventory="gateway/network-intel.db"
inventory_marker="$state_dir/.network-intel-ever-staged"
if [[ -e "$state_dir/network-intel.db" || -L "$state_dir/network-intel.db" ]]; then
  if timeout "${SQLITE_BACKUP_TIMEOUT_SEC:-180}" python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" stage "$REMOTE_DIR" \
    --stage "$RECOVERY_STAGE" --gateway-state "$state_dir" --only "$inventory" --require "$inventory" --append-manifest; then
    touch "$inventory_marker" 2>/dev/null || true
  else
    log "WARN: inventory history could not be staged; critical backup continues"
    aux_failed=1
    aux_failed_list+=("$inventory")
  fi
elif [[ "${LAN_WATCH_ENABLED:-true}" == "true" && -f "$inventory_marker" ]]; then
  log "WARN: expected inventory history DB missing after prior backup: $inventory"
  aux_failed=1
  aux_failed_list+=("$inventory")
fi
if (( aux_failed )); then
  printf '%s\n' "${aux_failed_list[@]}" >"$RECOVERY_STAGE/sqlite-missing-required.txt"
fi
aliases="${ADGUARD_CLIENT_ALIASES_PATH:-/var/lib/pi-gateway/client-aliases.json}"
if [[ -r "$aliases" ]]; then
  install -m 600 "$aliases" "$RECOVERY_STAGE/client-aliases.json"
fi
run_restic() {
  local -a extra_mounts=()
  local part relative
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
  if [[ -d "$OPENBOT_BACKUP_DIR" ]]; then
    extra_mounts+=(-v "$OPENBOT_BACKUP_DIR:/backup/openbot:ro")
  fi
  if [[ -d "$native/fleet" ]]; then
    extra_mounts+=(-v "$native/fleet:/backup/openbot-fleet:ro")
  fi
  for part in Agents Shared; do
    if [[ -d "$native/OpenBot/$part" && ! -L "$native/OpenBot/$part" ]]; then
      extra_mounts+=(-v "$native/OpenBot/$part:/backup/openbot-user/$part:ro")
    fi
  done
  for part in config.yaml sessions; do
    if [[ -e "$native/hermes/$part" && ! -L "$native/hermes/$part" ]]; then
      extra_mounts+=(-v "$native/hermes/$part:/backup/openbot-hermes/$part:ro")
    fi
  done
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
  if grep -Fxq "$inventory" "$RECOVERY_STAGE/sqlite-manifest.txt"; then
    extra_paths+=("/backup/$inventory")
  fi
  if (( aux_failed )); then
    extra_paths+=(/backup/recovery/sqlite-missing-required.txt)
  fi
  [[ ! -f "$RECOVERY_STAGE/client-aliases.json" ]] || extra_paths+=(/backup/recovery/client-aliases.json)
  while IFS= read -r relative; do
    extra_excludes+=(--exclude "/backup/${relative}-wal" --exclude "/backup/${relative}-shm"
      --exclude "/backup/${relative}-journal")
  done <"$RECOVERY_STAGE/sqlite-manifest.txt"
  # Without a verified overlay, the parent /backup/data mount exposes the live database.
  for relative in "${aux_databases[@]}"; do
    if ! grep -Fxq "$relative" "$RECOVERY_STAGE/sqlite-manifest.txt"; then
      extra_excludes+=(--exclude "/backup/$relative" --exclude "/backup/${relative}-wal"
        --exclude "/backup/${relative}-shm" --exclude "/backup/${relative}-journal")
      [[ ! -e "$REMOTE_DIR/$relative" ]] || aux_incomplete=1
    fi
  done
  local data_norm="${DATA_ROOT%/}"
  local repo_norm="${REPO_HOST_PATH%/}"
  if [[ "$repo_norm" == "${data_norm}/"* ]]; then
    local rel="${repo_norm#"${data_norm}/"}"
    extra_excludes+=(--exclude "/backup/data/${rel}")
  fi
  if [[ -f "${REMOTE_DIR}/.env" ]]; then
    extra_paths+=(/backup/env/.env)
  fi
  if [[ -d "$OPENBOT_BACKUP_DIR" ]]; then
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
  if [[ -d "$native/fleet" ]]; then
    extra_paths+=(/backup/openbot-fleet)
  fi
  if [[ -d "$native/OpenBot/Agents" || -d "$native/OpenBot/Shared" ]]; then
    extra_paths+=(/backup/openbot-user)
  fi
  if [[ -f "$RECOVERY_STAGE/openbot-hermes/state.db" || -e "$native/hermes/config.yaml" || -d "$native/hermes/sessions" ]]; then
    extra_paths+=(/backup/openbot-hermes)
  fi
  if [[ -f "$RECOVERY_STAGE/openbot-devin/sessions.db" ]]; then
    extra_paths+=(/backup/openbot-devin)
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
if [[ "$aux_failed" -ne 0 || "$aux_incomplete" -ne 0 ]]; then
  log "WARN: retention skipped after auxiliary database failure"
elif [[ "${1:-}" != --no-retention ]] && ! run_restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune; then
  log "WARN: retention failed; the new snapshot was written; no automatic repair"
fi
run_restic snapshots --group-by "" --latest 1
latest_json="$(run_restic snapshots --group-by "" --latest 1 --json 2>/dev/null || true)"
if [[ -n "$latest_json" ]]; then
  python3 - "$state_dir/last-local-snapshot.json" "$latest_json" "$aux_failed" <<'PY' 2>/dev/null || true
import json, os, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path

dst, raw, aux = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
rows = json.loads(raw)
if isinstance(rows, list) and rows:
    snap = rows[-1]
    sid = str(snap.get("short_id") or snap.get("id") or "")[:12]
    stime = str(snap.get("time") or "")
    if sid:
        payload = {
            "snapshot_id": sid,
            "snapshot_time": stime,
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "aux_failed": aux,
        }
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(dst.parent), prefix=".snap-")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
PY
fi
fix_repo_ownership
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
if [[ "$aux_failed" -eq 0 && "$aux_incomplete" -eq 0 ]]; then
  if [[ "${NOTIFY_BACKUP_OK:-false}" == "true" ]]; then
    notify_backup_ok "$STAMP" || true
  else
    # Clear any prior backup failure state silently so recovery is recorded
    notify_state_clear "restic-fail" 2>/dev/null || true
  fi
fi
if [[ "${1:-}" != --no-retention && -x "$SCRIPT_DIR/restic-offsite-copy.sh" ]]; then
  if ! bash "$SCRIPT_DIR/restic-offsite-copy.sh"; then
    log "WARN: offsite copy basarisiz (local backup OK)"
  fi
fi
if [[ "$aux_failed" -ne 0 ]]; then
  log "ERROR: critical backup OK, auxiliary DB staging failed: ${aux_failed_list[*]}"
  notify_backup_fail "$STAMP" "Critical backup OK; auxiliary DB failed: ${aux_failed_list[*]}" || true
  exit 1
fi
log "Tamamlandi"
