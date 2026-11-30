#!/usr/bin/env bash
# Mac: restic restore drill — latest snapshot -> temp, verify, stamp (3-2-1 confidence)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
load_env

PI_USER="${PI_USER:-pi}"
PI_HOST="$(deploy_host)"
LOCAL_DEST="${MAC_BACKUP_DEST:-$HOME/Backups/pi-gateway}"
LOCAL_REPO="${LOCAL_DEST}/restic"
# shellcheck source=../lib/images.sh
source "$SCRIPT_DIR/../lib/images.sh"
RESTIC_IMAGE="${RESTIC_IMAGE:-$(pg_compose_image restic || true)}"
[[ -n "$RESTIC_IMAGE" ]] || { echo "[restic] ERROR: restic image not found in compose/docker-compose.yml" >&2; exit 1; }
DRILL_SUBSET="${RESTIC_DRILL_SUBSET:-latest}"
DRILL_TIMEOUT_SEC="${RESTIC_DRILL_TIMEOUT_SEC:-1800}"
DRILL_MARKER_LOCAL="${LOCAL_DEST}/.last-restore-drill"
DRILL_MARKER_PI="${DRILL_MARKER_PI:-/var/lib/pi-gateway/last-backup-restore-drill}"
DRILL_FAILURE_MARKER_LOCAL="${LOCAL_DEST}/.last-restore-drill-failure"
DRILL_FAILURE_MARKER_PI="${DRILL_FAILURE_MARKER_PI:-/var/lib/pi-gateway/last-backup-restore-drill-failure}"

log() { echo "[backup-drill] $*"; }
record_failure() {
  mkdir -p "$LOCAL_DEST" 2>/dev/null || true
  date -Iseconds >"$DRILL_FAILURE_MARKER_LOCAL" 2>/dev/null || true
  if [[ -n "$PI_HOST" ]]; then
    if ssh -o ConnectTimeout=10 -o BatchMode=yes "$PI_USER@$PI_HOST" \
      "sudo mkdir -p /var/lib/pi-gateway && sudo chown '$PI_USER:$PI_USER' /var/lib/pi-gateway && date -Iseconds | sudo tee '$DRILL_FAILURE_MARKER_PI' >/dev/null && sudo chmod 644 '$DRILL_FAILURE_MARKER_PI'" \
      >/dev/null 2>&1; then
      log "Pi failure marker: $DRILL_FAILURE_MARKER_PI"
    else
      log "WARN: Pi failure marker yazilamadi (SSH/sudo)"
    fi
  fi
}
die() { echo "[backup-drill] HATA: $*" >&2; record_failure; exit 1; }

[[ "${ENABLE_RESTIC:-true}" == "true" ]] || { log "atlandi (ENABLE_RESTIC=false)"; exit 0; }
[[ -n "${RESTIC_PASSWORD:-}" ]] || die "RESTIC_PASSWORD .env icinde bos"
[[ -d "$LOCAL_REPO" ]] || die "offsite repo yok — once make backup-pull"

tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT
log "restore $DRILL_SUBSET -> $tmpdir"
restore_rc=1
if docker info >/dev/null 2>&1; then
  if run_with_timeout "$DRILL_TIMEOUT_SEC" docker run --rm --network none \
    -e RESTIC_PASSWORD \
    -v "${LOCAL_REPO}:/repo:ro" \
    -v "${tmpdir}:/restore" \
    "$RESTIC_IMAGE" \
    -r "local:/repo" --no-lock restore "$DRILL_SUBSET" --target /restore; then
    restore_rc=0
  else
    restore_rc=$?
  fi
elif command -v restic >/dev/null 2>&1; then
  log "docker yok — native restic"
  if run_with_timeout "$DRILL_TIMEOUT_SEC" env RESTIC_PASSWORD="$RESTIC_PASSWORD" \
    restic -r "$LOCAL_REPO" --no-lock restore "$DRILL_SUBSET" --target "$tmpdir"; then
    restore_rc=0
  else
    restore_rc=$?
  fi
else
  die "restic restore basarisiz (docker yok, native restic yok)"
fi

[[ -d "$tmpdir/backup/config" && -d "$tmpdir/backup/compose" && -d "$tmpdir/backup/data" ]] \
  || die "restore: config/compose/data eksik (restic_rc=$restore_rc)"
file_count="$(find "$tmpdir/backup/data" -type f 2>/dev/null | wc -l | tr -d ' ')"
[[ "${file_count:-0}" -gt 0 ]] || die "restore: backup/data bos (restic_rc=$restore_rc)"
if [[ "$restore_rc" -ne 0 ]]; then
  die "restic rc=$restore_rc — config+compose duruyor, bazi data blob atlandi; basari damgasi yazilmadi"
fi
python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" verify "$tmpdir/backup" \
  || die "restored application database verification failed"
if [[ -f "$tmpdir/backup/recovery/client-aliases.json" ]]; then
  python3 -c 'import json,sys; sys.exit(not isinstance(json.load(open(sys.argv[1])),dict))' \
    "$tmpdir/backup/recovery/client-aliases.json" || die "restored device aliases are invalid"
fi

log "OK restore verify: config+compose+data (${file_count} dosya)"
date -Iseconds >"$DRILL_MARKER_LOCAL"
rm -f "$DRILL_FAILURE_MARKER_LOCAL"
log "Mac stamp: $DRILL_MARKER_LOCAL"

if [[ -n "$PI_HOST" ]]; then
  if ssh -o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 "$PI_USER@$PI_HOST" \
    "sudo mkdir -p /var/lib/pi-gateway && sudo chown '$PI_USER:$PI_USER' /var/lib/pi-gateway && date -Iseconds | sudo tee '$DRILL_MARKER_PI' >/dev/null && sudo chmod 644 '$DRILL_MARKER_PI' && sudo rm -f '$DRILL_FAILURE_MARKER_PI'" 2>/dev/null; then
    log "Pi stamp: $DRILL_MARKER_PI"
  else
    log "WARN: Pi drill stamp yazilamadi (SSH/sudo)"
  fi
fi

log "Tamamlandi"
