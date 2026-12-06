#!/usr/bin/env bash
# Mac: Pi Restic repo + config yedegini cek (offsite 3-2-1 icin)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
load_env

PI_USER="${PI_USER:-pi}"
PI_HOST="$(deploy_host)"
REMOTE_DIR="${REMOTE_DIR:-/home/$PI_USER/pi-gateway}"
LOCAL_DEST="${MAC_BACKUP_DEST:-$HOME/Backups/pi-gateway}"
RESTIC_REMOTE="${RESTIC_REPOSITORY:-${REMOTE_DIR}/data/backups/restic}"
# shellcheck source=../lib/images.sh
source "$SCRIPT_DIR/../lib/images.sh"
RESTIC_IMAGE="${RESTIC_IMAGE:-$(pg_compose_image restic || true)}"
[[ -n "$RESTIC_IMAGE" ]] || { echo "[restic] ERROR: restic image not found in compose/docker-compose.yml" >&2; exit 1; }
RESTIC_REINIT_MARKER="${RESTIC_REINIT_MARKER:-/var/lib/pi-gateway/restic-reinit}"

[[ -n "$PI_HOST" ]] || die "PI_STATIC_IP gerekli"

log() { echo "[backup-pull] $*"; }

[[ "${ENABLE_RESTIC:-true}" == "true" ]] || { log "atlandi (ENABLE_RESTIC=false)"; exit 0; }
[[ -n "${RESTIC_PASSWORD:-}" ]] || die "RESTIC_PASSWORD .env icinde bos"

mkdir -p "$LOCAL_DEST/restic" "$LOCAL_DEST/config-snapshots"

repo_snapshot_meta() {
  local repo="$1"
  [[ -d "$repo" ]] || { echo "0  "; return 0; }
  local out cfg_id=""
  if command -v restic >/dev/null 2>&1; then
    out="$(run_with_timeout 120 env RESTIC_PASSWORD="$RESTIC_PASSWORD" \
      restic -r "$repo" --no-lock snapshots --json 2>/dev/null)" || { echo "0  "; return 0; }
    cfg_id="$(run_with_timeout 30 env RESTIC_PASSWORD="$RESTIC_PASSWORD" \
      restic -r "$repo" --no-lock cat config 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)"
  elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    out="$(run_with_timeout 120 docker run --rm --network none \
      -e RESTIC_PASSWORD \
      -v "${repo}:/repo:ro" \
      "$RESTIC_IMAGE" -r "local:/repo" --no-lock snapshots --json 2>/dev/null)" || { echo "0  "; return 0; }
    cfg_id="$(run_with_timeout 30 docker run --rm --network none \
      -e RESTIC_PASSWORD \
      -v "${repo}:/repo:ro" \
      "$RESTIC_IMAGE" -r "local:/repo" --no-lock cat config 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)"
  else
    echo "0  "
    return 0
  fi
  SNAP_JSON="$out" python3 - "$cfg_id" <<'PY' 2>/dev/null || echo "0  "
import json, os, sys
cfg_id = sys.argv[1]
d = json.loads(os.environ.get("SNAP_JSON") or "[]")
if not isinstance(d, list) or not d:
    print(f"0  {cfg_id}")
else:
    latest = max((str(s.get("time") or "") for s in d), default="")
    print(f"{len(d)} {latest} {cfg_id}")
PY
}

check_restic_repo() {
  local repo="$1"
  local timeout_sec="${RESTIC_PULL_CHECK_TIMEOUT_SEC:-600}"
  # ponytail: Mac native restic (0.19+) Pi pin (0.17.x) ile farkli check sonucu verebilir; :ro mount --no-lock sart
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    run_with_timeout "$timeout_sec" docker run --rm --network none \
      -e RESTIC_PASSWORD \
      -v "${repo}:/repo:ro" \
      "$RESTIC_IMAGE" -r "local:/repo" --no-lock check >/dev/null
  elif command -v restic >/dev/null 2>&1; then
    run_with_timeout "$timeout_sec" env RESTIC_PASSWORD="$RESTIC_PASSWORD" \
      restic -r "$repo" --no-lock check >/dev/null
  else
    return 1
  fi
}

SSH_OPTS=(-o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3)
RSYNC_SSH="ssh -o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3"
# Mac uyku uyanma yarisi (launchd): Pi SSH erisimi icin kisa bekleme
for _try in 1 2 3 4 5 6; do
  if ssh "${SSH_OPTS[@]}" "$PI_USER@$PI_HOST" true 2>/dev/null; then
    break
  fi
  [[ "$_try" -eq 6 ]] && die "Pi SSH erisilemedi: $PI_USER@$PI_HOST"
  sleep 10
done

# Reinit / shrink gate: --delete eski offsite'i silmesin
if ssh "${SSH_OPTS[@]}" "$PI_USER@$PI_HOST" \
  "test -f '$RESTIC_REINIT_MARKER'" 2>/dev/null; then
  die "Pi restic-reinit marker var ($RESTIC_REINIT_MARKER) — --delete yasak. Corrupt repo inceleyin; marker'i bilinçli silin."
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
stage_root="$LOCAL_DEST/.restic-stage.$$"
stage_restic="$stage_root/restic"
stage_config="$LOCAL_DEST/config-snapshots/.stage-$STAMP"
trap 'rm -rf "$stage_root" "$stage_config"' EXIT
mkdir -p "$stage_restic" "$stage_config"
log "Restic repo cekiliyor (incremental --link-dest): $PI_USER@$PI_HOST:$RESTIC_REMOTE"
rsync_link_args=()
[[ -d "$LOCAL_DEST/restic" ]] && rsync_link_args=(--link-dest="$LOCAL_DEST/restic")
if ! rsync -az --timeout=300 -e "$RSYNC_SSH" \
  "${rsync_link_args[@]}" \
  "$PI_USER@$PI_HOST:$RESTIC_REMOTE/" \
  "$stage_restic/"; then
  die "Pi restic repo cekilemedi: $RESTIC_REMOTE"
fi
read -r remote_n remote_latest remote_id <<<"$(repo_snapshot_meta "$stage_restic")"
read -r local_n local_latest local_id <<<"$(repo_snapshot_meta "$LOCAL_DEST/restic")"
log "snapshot remote=${remote_n:-0} (${remote_latest:-none}) local=${local_n:-0} (${local_latest:-none})"
if [[ "${remote_n:-0}" -eq 0 ]]; then
  die "Pi restic repo bos veya okunamadi — offsite ezilmez"
fi
if [[ "${local_n:-0}" -gt 0 && "${ALLOW_SHRINK:-}" != "yes" ]]; then
  if [[ -n "$local_id" && -n "$remote_id" && "$remote_id" != "$local_id" ]]; then
    die "Restic repo ID degisti (reinit?) — bilincli onay icin ALLOW_SHRINK=yes"
  fi
  if [[ -n "$local_latest" && -n "$remote_latest" && "$remote_latest" < "$local_latest" ]]; then
    die "remote en yeni snapshot ($remote_latest) < local ($local_latest) — geri sarma reddedildi; ALLOW_SHRINK=yes"
  fi
  if [[ "${remote_n:-0}" -lt "${local_n:-0}" ]]; then
    log "INFO: remote snapshot sayisi retention budamasi ile azaldi ($local_n -> $remote_n; repo ID ve en yeni snapshot dogrulandi)"
  fi
fi

log "Restic repository check"
check_restic_repo "$stage_restic" \
  || die "Restic repository check basarisiz — .last-success yazilmiyor"

previous_restic="$LOCAL_DEST/.restic-previous.$$"
if [[ -d "$LOCAL_DEST/restic" ]]; then
  mv "$LOCAL_DEST/restic" "$previous_restic" \
    || die "mevcut offsite repo staging gecisi basarisiz"
fi
if ! mv "$stage_restic" "$LOCAL_DEST/restic"; then
  [[ -d "$previous_restic" ]] && mv "$previous_restic" "$LOCAL_DEST/restic" || true
  die "offsite repo atomic gecisi basarisiz"
fi
rm -rf "$previous_restic"

log "Config snapshot (secrets haric)"
if ! rsync -avz --timeout=120 -e "$RSYNC_SSH" \
  --exclude '.env' \
  --exclude 'data/**' \
  --exclude 'crowdsec/bouncer/local_api_credentials.yaml' \
  --exclude 'adguard/AdGuardHome.yaml' \
  --exclude 'gatus/config.yaml' \
  --exclude 'caddy/certs' \
  --exclude 'caddy/Caddyfile' \
  --exclude 'caddy/.prometheus-health.bcrypt' \
  --exclude 'caddy/.prometheus-rollback-*/' \
  --exclude 'tailscale/acl.hujson' \
  "$PI_USER@$PI_HOST:$REMOTE_DIR/config/" \
  "$stage_config/"; then
  die "config snapshot basarisiz — .last-success yazilmiyor"
fi
mv "$stage_config" "$LOCAL_DEST/config-snapshots/$STAMP" \
  || die "config snapshot atomic gecisi basarisiz"

date -Iseconds >"$LOCAL_DEST/.last-success"
log "Stamp: $LOCAL_DEST/.last-success"

if ssh -o ConnectTimeout=10 -o BatchMode=yes "$PI_USER@$PI_HOST" \
  "sudo mkdir -p /var/lib/pi-gateway && sudo chown '$PI_USER:$PI_USER' /var/lib/pi-gateway && date -Iseconds | sudo tee /var/lib/pi-gateway/last-offsite-backup >/dev/null && sudo chmod 644 /var/lib/pi-gateway/last-offsite-backup" \
  2>/dev/null; then
  log "Pi marker: /var/lib/pi-gateway/last-offsite-backup"
else
  log "WARN: Pi offsite marker yazilamadi (SSH/sudo) — Mac stamp yine de gecerli"
fi

drill_marker="$LOCAL_DEST/.last-restore-drill"
drill_interval_sec="${RESTIC_AUTO_DRILL_INTERVAL_SEC:-2160000}"
drill_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backup-restore-drill.sh"
if [[ "${RESTIC_AUTO_DRILL:-true}" == "true" && -x "$drill_script" ]] && {
  [[ ! -f "$drill_marker" ]] || python3 -c 'import os,sys,time; sys.exit(0 if time.time()-os.path.getmtime(sys.argv[1]) >= int(sys.argv[2]) else 1)' "$drill_marker" "$drill_interval_sec"
}; then
  log "Aylik otomatik restore drill basliyor..."
  if bash "$drill_script"; then
    log "Otomatik restore drill tamamlandi"
  else
    log "WARN: Otomatik restore drill basarisiz — offsite yedek yine gecerli"
  fi
fi

log "Tamamlandi: $LOCAL_DEST"
