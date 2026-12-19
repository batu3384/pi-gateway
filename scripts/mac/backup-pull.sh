#!/usr/bin/env bash
# Mac: Pi Restic repo + config yedegini cek (offsite 3-2-1 icin)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
keep_prev="${MAC_BACKUP_KEEP_PREVIOUS:-}"
auto_drill="${RESTIC_AUTO_DRILL:-}"
load_env
keep_prev="${keep_prev:-${MAC_BACKUP_KEEP_PREVIOUS:-2}}"
auto_drill="${auto_drill:-${RESTIC_AUTO_DRILL:-true}}"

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
export RESTIC_PASSWORD
[[ "$keep_prev" =~ ^[1-9][0-9]{0,8}$ ]] || die "MAC_BACKUP_KEEP_PREVIOUS must retain at least one generation"
[[ "$auto_drill" == true || "$auto_drill" == false ]] || die "Invalid RESTIC_AUTO_DRILL"
drill_interval_sec="${RESTIC_AUTO_DRILL_INTERVAL_SEC:-2160000}"
[[ "$drill_interval_sec" =~ ^[0-9]{1,9}$ ]] || die "Invalid RESTIC_AUTO_DRILL_INTERVAL_SEC"

umask 077
mkdir -p "$LOCAL_DEST/config-snapshots"
lock="$LOCAL_DEST/.pull-lock"
mkdir "$lock" || die "Backup pull already running or interrupted; inspect .pull-lock"
trap 'rmdir "$lock"' EXIT

repo_snapshot_meta() {
  local repo="$1"
  if [[ ! -e "$repo" && ! -L "$repo" ]]; then echo 0; return 0; fi
  [[ -d "$repo" && ! -L "$repo" ]] || return 1
  local first_entry
  first_entry="$(find "$repo" -mindepth 1 -print -quit)" || return 1
  if [[ -z "$first_entry" ]]; then echo 0; return 0; fi
  local out cfg_id=""
  if command -v restic >/dev/null 2>&1; then
    out="$(run_with_timeout 120 \
      restic -r "$repo" --no-lock snapshots --json 2>/dev/null)" || return 1
    cfg_id="$(run_with_timeout 30 \
      restic -r "$repo" --no-lock cat config 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)"
  elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    out="$(run_with_timeout 120 docker run --rm --network none \
      -e RESTIC_PASSWORD \
      -v "${repo}:/repo:ro" \
      "$RESTIC_IMAGE" -r "local:/repo" --no-lock snapshots --json 2>/dev/null)" || return 1
    cfg_id="$(run_with_timeout 30 docker run --rm --network none \
      -e RESTIC_PASSWORD \
      -v "${repo}:/repo:ro" \
      "$RESTIC_IMAGE" -r "local:/repo" --no-lock cat config 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)"
  else
    return 1
  fi
  SNAP_JSON="$out" python3 - "$cfg_id" <<'PY'
from datetime import datetime, timezone
import json, os, sys
cfg_id = sys.argv[1]
d = json.loads(os.environ["SNAP_JSON"])
if not cfg_id or not isinstance(d, list) or not d:
    sys.exit("Missing repository identity or snapshots")
times = [datetime.fromisoformat(s["time"].replace("Z", "+00:00")) for s in d]
if any(t.tzinfo is None for t in times):
    sys.exit("Snapshot has no UTC offset")
if max(times) > datetime.now(timezone.utc):
    sys.exit("Snapshot timestamp is in the future")
latest_idx = max(range(len(times)), key=lambda i: times[i])
latest_snap = d[latest_idx]
latest_snap_id = str(latest_snap.get("short_id") or latest_snap.get("id") or "")[:12]
print(len(d), times[latest_idx].astimezone(timezone.utc).isoformat(timespec="microseconds"), cfg_id, latest_snap_id)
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
    run_with_timeout "$timeout_sec" \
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
else
  [[ "$?" == 1 ]] || die "Pi reinit marker could not be checked; existing copy preserved"
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
stage_root="$(mktemp -d "$LOCAL_DEST/.restic-stage.XXXXXXXX")"
stage_restic="$stage_root/restic"
stage_config="$stage_root/config"
trap 'rm -rf "$stage_root"; rmdir "$lock"' EXIT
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
remote_meta="$(repo_snapshot_meta "$stage_restic")" || die "Pi repository metadata unreadable"
local_meta="$(repo_snapshot_meta "$LOCAL_DEST/restic")" || die "Existing backup unreadable; refusing replacement"
read -r remote_n remote_latest remote_id remote_snap_id <<<"$remote_meta"
read -r local_n local_latest local_id _local_snap_id <<<"$local_meta"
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

log "Config snapshot (secrets haric)"
if ! rsync -avz --timeout=120 -e "$RSYNC_SSH" \
  --exclude '.env' \
  --exclude 'data/**' \
  --exclude 'crowdsec/bouncer/local_api_credentials.yaml' \
  --exclude 'adguard/AdGuardHome.yaml' \
  --exclude 'gatus/config.yaml' \
  --include 'caddy/Caddyfile.template' \
  --include 'caddy/Caddyfile.tls.template' \
  --exclude 'caddy/*' \
  --exclude 'tailscale/acl.hujson' \
  "$PI_USER@$PI_HOST:$REMOTE_DIR/config/" \
  "$stage_config/"; then
  die "config snapshot basarisiz — .last-success yazilmiyor"
fi
previous_restic="$LOCAL_DEST/.restic-previous.$STAMP"
[[ ! -e "$previous_restic" && ! -e "$LOCAL_DEST/config-snapshots/$STAMP" ]] || die "Backup generation already exists"
mv "$stage_config" "$LOCAL_DEST/config-snapshots/$STAMP" \
  || die "config snapshot atomic gecisi basarisiz"
if [[ -d "$LOCAL_DEST/restic" ]]; then
  mv "$LOCAL_DEST/restic" "$previous_restic" || die "Cannot preserve previous generation"
fi
if ! mv "$stage_restic" "$LOCAL_DEST/restic"; then
  [[ ! -d "$previous_restic" ]] || mv "$previous_restic" "$LOCAL_DEST/restic"
  die "Cannot publish verified repository"
fi

date -Iseconds >"$LOCAL_DEST/.last-success"
[[ -n "${remote_latest:-}" ]] && printf '%s\n' "$remote_latest" >"$LOCAL_DEST/.last-snapshot-time"
log "Stamp: $LOCAL_DEST/.last-success (latest snapshot: ${remote_latest:-unknown})"

# Record real snapshot age (not just pull time) on Pi so re-pulling a stale snapshot never resets SLA.
if ! ssh "${SSH_OPTS[@]}" "$PI_USER@$PI_HOST" "python3 - '${remote_latest}|${remote_snap_id:-}'" <<'PY'
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile

root = Path("/var/lib/pi-gateway")
parts = sys.argv[1].split("|", 1)
snapshot = datetime.fromisoformat(parts[0])
snap_id = parts[1][:12] if len(parts) > 1 else ""
pulled = datetime.now(timezone.utc)
if snapshot > pulled:
    sys.exit("Snapshot timestamp is ahead of Pi time")
for name, stamp in (("last-offsite-pull", pulled), ("last-offsite-backup", snapshot)):
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
        tmp.write(stamp.isoformat() + "\n")
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.utime(tmp.name, (stamp.timestamp(), stamp.timestamp()))
        os.fsync(tmp.fileno())
    os.replace(tmp.name, root / name)
if snap_id:
    passport = {
        "snapshot_id": snap_id,
        "snapshot_time": snapshot.isoformat(),
        "pulled_at": pulled.isoformat(timespec="seconds"),
    }
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
        json.dump(passport, tmp)
        tmp.write("\n")
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.fsync(tmp.fileno())
    os.replace(tmp.name, root / "last-offsite-snapshot.json")
PY
then
  die "Mac repository copied; Pi freshness markers failed. Previous generations retained."
fi

drill_marker="$LOCAL_DEST/.last-restore-drill"
drill_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backup-restore-drill.sh"
if [[ "$auto_drill" == "true" ]] && {
  [[ ! -f "$drill_marker" || -f "$LOCAL_DEST/.last-restore-drill-failure" ]] ||
    python3 -c 'import os,sys,time; sys.exit(int(0 <= time.time()-os.path.getmtime(sys.argv[1]) < int(sys.argv[2])))' "$drill_marker" "$drill_interval_sec"
}; then
  log "Aylik otomatik restore drill basliyor..."
  bash "$drill_script" || die "Restore drill failed; previous generations retained"
  # Repository checks alone cannot detect missing application databases.
  if [[ "${RESTIC_DRILL_SUBSET:-latest}" == latest ]]; then
    prev_dirs=()
    for generation in "$LOCAL_DEST"/.restic-previous.*; do
      [[ -d "$generation" && ! -L "$generation" && -f "$generation/config" ]] || continue
      [[ "${generation##*/}" =~ ^\.restic-previous\.[0-9]{8}-[0-9]{6}$ ]] || continue
      prev_dirs+=("$generation")
    done
    for ((i=0; i<${#prev_dirs[@]}-keep_prev; i++)); do
      [[ "${prev_dirs[i]}" < "$previous_restic" ]] || continue
      rm -rf -- "${prev_dirs[i]}"
    done
  fi
fi

log "Tamamlandi: $LOCAL_DEST"
