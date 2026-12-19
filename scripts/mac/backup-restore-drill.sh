#!/usr/bin/env bash
# Mac: restic restore drill — latest snapshot -> temp, verify, stamp (3-2-1 confidence)
set -euo pipefail
offline=false
json_report=false
if [[ "$#" -eq 2 && "$1" == "--offline" && "$2" == "--json" ]]; then
  offline=true
  json_report=true
  exec 3>&1 1>&2
elif [[ "$#" -eq 1 && "$1" == "--offline" ]]; then
  offline=true
elif [[ "$#" -ne 0 ]]; then
  echo "Usage: $0 [--offline [--json]]" >&2
  exit 2
fi
readonly offline json_report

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
DRILL_SUBSET="${RESTIC_DRILL_SUBSET:-latest}"
DRILL_TIMEOUT_SEC="${RESTIC_DRILL_TIMEOUT_SEC:-1800}"
DRILL_MARKER_LOCAL="${LOCAL_DEST}/.last-restore-drill"
DRILL_MARKER_PI="${DRILL_MARKER_PI:-/var/lib/pi-gateway/last-backup-restore-drill}"
DRILL_FAILURE_MARKER_LOCAL="${LOCAL_DEST}/.last-restore-drill-failure"
DRILL_FAILURE_MARKER_PI="${DRILL_FAILURE_MARKER_PI:-/var/lib/pi-gateway/last-backup-restore-drill-failure}"

log() { echo "[backup-drill] $*"; }
record_failure() {
  [[ "$offline" == false ]] || return 0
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

if [[ "$offline" == false && "${ENABLE_RESTIC:-true}" != "true" ]]; then
  log "atlandi (ENABLE_RESTIC=false)"
  exit 0
fi
[[ -n "${RESTIC_PASSWORD:-}" ]] || die "RESTIC_PASSWORD .env icinde bos"
export RESTIC_PASSWORD
[[ "$DRILL_SUBSET" == latest || "$DRILL_SUBSET" =~ ^[[:xdigit:]]{8,64}$ ]] \
  || die "snapshot selector must be latest or a hexadecimal snapshot ID"
[[ -d "$LOCAL_REPO" ]] || die "offsite repo yok — once make backup-pull"

offline_restic() (
  unset RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND RESTIC_REPOSITORY RESTIC_REPOSITORY_FILE RESTIC_HOST
  run_with_timeout "$DRILL_TIMEOUT_SEC" restic -r "local:$LOCAL_REPO" --no-lock --no-cache "$@"
)

if [[ "$offline" == true ]]; then
  command -v restic >/dev/null || die "offline drill requires native restic"
  LOCAL_REPO="$(cd -P -- "$LOCAL_REPO" && pwd)" || die "cannot resolve the local repository"
  scratch_parent="$(cd -P -- "${TMPDIR:-/tmp}" && pwd)" || die "cannot resolve the temporary directory"
  backup_root="$(cd -P -- "$LOCAL_DEST" && pwd)" || die "cannot resolve the backup directory"
  project_root="$(cd -P -- "$PROJECT_DIR" && pwd)" || die "cannot resolve the project directory"
  for protected_root in "$LOCAL_REPO" "$backup_root" "$project_root"; do
    case "$scratch_parent/" in
      "${protected_root%/}/"*) die "temporary directory must be outside the backup and project directories" ;;
    esac
  done
  started=$SECONDS
  metadata="$(offline_restic snapshots --json "$DRILL_SUBSET" | python3 -c '
import datetime, json, re, sys
rows = json.load(sys.stdin)
if not isinstance(rows, list) or len(rows) != 1:
    sys.exit("Snapshot selector did not identify exactly one snapshot")
snapshot = rows[0]
identifier = snapshot["id"]
if not re.fullmatch(r"[0-9a-f]{64}", identifier):
    sys.exit("Restic returned an invalid snapshot ID")
stamp = datetime.datetime.fromisoformat(snapshot["time"].replace("Z", "+00:00"))
if stamp.utcoffset() is None:
    sys.exit("Restic returned a snapshot without a time zone")
print(identifier, stamp.astimezone(datetime.timezone.utc).isoformat(timespec="seconds"))
')" || die "could not identify the local snapshot"
  read -r DRILL_SUBSET snapshot_time <<<"$metadata"
  restore_bytes="$(offline_restic stats --mode restore-size --json "$DRILL_SUBSET" |
    python3 -c '
import json, shutil, sys
stats = json.load(sys.stdin)
size = stats.get("total_size")
if stats.get("snapshots_count") != 1 or type(size) is not int or size <= 0:
    sys.exit("Restic did not return a positive size for one snapshot")
available = shutil.disk_usage(sys.argv[1]).free
required = size + max(64 * 1024 ** 2, size // 20)
if available < required:
    sys.exit(f"Insufficient scratch space: required_bytes={required} available_bytes={available}")
print(size)
' "$scratch_parent")" || die "restore size or scratch space could not be verified"
  tmpdir="$(mktemp -d "$scratch_parent/restic-offline.XXXXXX")"
else
  RESTIC_IMAGE="${RESTIC_IMAGE:-$(pg_compose_image restic || true)}"
  [[ -n "$RESTIC_IMAGE" ]] || { echo "[restic] ERROR: restic image not found in compose/docker-compose.yml" >&2; exit 1; }
  tmpdir="$(mktemp -d)"
fi
trap 'rm -rf "$tmpdir"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
target="$tmpdir/restore"
mkdir -m 700 "$target"
log "restore $DRILL_SUBSET -> $target"
restore_rc=1
if [[ "$offline" == true ]]; then
  if offline_restic restore "$DRILL_SUBSET" --target "$target" --verify; then
    restore_rc=0
  else
    restore_rc=$?
  fi
elif docker info >/dev/null 2>&1; then
  if run_with_timeout "$DRILL_TIMEOUT_SEC" docker run --rm --network none \
    -e RESTIC_PASSWORD \
    -v "${LOCAL_REPO}:/repo:ro" \
    -v "${target}:/restore" \
    "$RESTIC_IMAGE" \
    -r "local:/repo" --no-lock restore "$DRILL_SUBSET" --target /restore --verify; then
    restore_rc=0
  else
    restore_rc=$?
  fi
elif command -v restic >/dev/null 2>&1; then
  log "docker yok — native restic"
  if run_with_timeout "$DRILL_TIMEOUT_SEC" \
    restic -r "$LOCAL_REPO" --no-lock restore "$DRILL_SUBSET" --target "$target" --verify; then
    restore_rc=0
  else
    restore_rc=$?
  fi
else
  die "restic restore basarisiz (docker yok, native restic yok)"
fi

[[ ! -L "$target/backup" && ! -L "$target/backup/config" && ! -L "$target/backup/compose" && ! -L "$target/backup/data" \
  && -d "$target/backup/config" && -d "$target/backup/compose" && -d "$target/backup/data" ]] \
  || die "restore: config/compose/data eksik (restic_rc=$restore_rc)"
[[ -n "$(find "$target/backup/config" -type f -size +0c -print -quit)" ]] \
  || die "restore: config bos"
compose_ok=false
for file in docker-compose.yml docker-compose.yaml compose.yml compose.yaml; do
  candidate="$target/backup/compose/$file"
  if [[ -f "$candidate" && ! -L "$candidate" && -s "$candidate" ]]; then
    compose_ok=true
    break
  fi
done
[[ "$compose_ok" == true ]] || die "restore: compose tanimi eksik veya bos"
file_count="$(find "$target/backup/data" -type f -print0 | tr -cd '\0' | wc -c | tr -d ' ')"
[[ "${file_count:-0}" -gt 0 ]] || die "restore: backup/data bos (restic_rc=$restore_rc)"
if [[ "$restore_rc" -ne 0 ]]; then
  die "restic rc=$restore_rc — config+compose duruyor, bazi data blob atlandi; basari damgasi yazilmadi"
fi
run_with_timeout "$DRILL_TIMEOUT_SEC" python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" verify "$target/backup" \
  || die "restored application database verification failed"
aliases="$target/backup/recovery/client-aliases.json"
if [[ -e "$aliases" || -L "$aliases" ]]; then
  [[ -f "$aliases" && ! -L "$aliases" ]] \
    || die "restored device aliases must be a regular file inside the snapshot"
  run_with_timeout "$DRILL_TIMEOUT_SEC" python3 -c '
import json, sys
with open(sys.argv[1], "rb") as source:
    raw = source.read(1024 * 1024 + 1)
sys.exit(len(raw) > 1024 * 1024 or not isinstance(json.loads(raw), dict))
' "$aliases" || die "restored device aliases are invalid"
fi

log "OK restore verify: config+compose+data (${file_count} dosya)"
if [[ "$offline" == true ]]; then
  elapsed=$((SECONDS - started))
  has_manifest=false
  [[ ! -f "$target/backup/recovery/sqlite-manifest.txt" ]] || has_manifest=true
  if "$json_report"; then
    rm -rf -- "$tmpdir" || die "temporary restore could not be removed"
    trap - EXIT
    python3 - "$DRILL_SUBSET" "$snapshot_time" "$restore_bytes" "$elapsed" "$has_manifest" >&3 <<'PY'
import datetime, json, sys
snapshot, stamp, size, seconds, manifest = sys.argv[1:]
print(json.dumps({
    "version": 1,
    "snapshot": snapshot,
    "snapshotTime": stamp,
    "verifiedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "restoreBytesEstimate": int(size),
    "elapsedSeconds": int(seconds),
    "sqliteManifestPresent": manifest == "true",
}))
PY
  else
    log "offline_verified snapshot=$DRILL_SUBSET snapshot_time=$snapshot_time restore_bytes_estimate=$restore_bytes elapsed_seconds=$elapsed"
  fi
  exit 0
fi
if [[ -n "$PI_HOST" ]]; then
  if ssh -o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 "$PI_USER@$PI_HOST" \
    "sudo mkdir -p /var/lib/pi-gateway && sudo chown '$PI_USER:$PI_USER' /var/lib/pi-gateway && date -Iseconds | sudo tee '$DRILL_MARKER_PI' >/dev/null && sudo chmod 644 '$DRILL_MARKER_PI' && sudo rm -f '$DRILL_FAILURE_MARKER_PI' && python3 - '$DRILL_SUBSET' '${snapshot_time:-}'" <<'PY' 2>/dev/null
import json, os, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path

root = Path("/var/lib/pi-gateway")
payload = {
    "snapshot_id": sys.argv[1][:12],
    "snapshot_time": sys.argv[2],
    "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "passed": True,
}
with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
    json.dump(payload, tmp)
    tmp.write("\n")
    tmp.flush()
    os.fchmod(tmp.fileno(), 0o644)
    os.fsync(tmp.fileno())
os.replace(tmp.name, root / "last-restore-drill.json")
PY
  then
    log "Pi stamp: $DRILL_MARKER_PI"
  else
    die "Restore verified but Pi drill marker failed; previous generations retained"
  fi
fi
date -Iseconds >"$DRILL_MARKER_LOCAL"
rm -f "$DRILL_FAILURE_MARKER_LOCAL"
log "Mac stamp: $DRILL_MARKER_LOCAL"

log "Tamamlandi"
