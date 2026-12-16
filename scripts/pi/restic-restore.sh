#!/usr/bin/env bash
# Restore a Restic snapshot into a staging directory — never in place.
# Usage: restic-restore.sh [--list] [--snapshot latest|ID] [--include /backup/data/<path>]... [--target DIR]
# Snapshot layout: /backup/{config,compose,data,env,openbot,openbot-fleet,openbot-env,openbot-user,openbot-hermes,recovery}
set -euo pipefail
export LC_ALL=C.UTF-8
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[restic-restore] ERROR: .env parse failed" >&2; exit 1; }
# shellcheck source=../lib/images.sh
source "$SCRIPT_DIR/../lib/images.sh"

die() { echo "[restic-restore] ERROR: $*" >&2; exit 1; }
repo="${RESTIC_REPOSITORY:-/mnt/ssd/pi-gateway-data/backups/restic}"
snapshot="latest"
target="/mnt/ssd/pi-gateway-restore/$(date +%Y%m%d-%H%M%S)"
list=false
includes=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --list) list=true ;;
    --snapshot) snapshot="${2:?--snapshot needs a value}"; shift ;;
    --include) includes+=(--include "${2:?--include needs a path}"); shift ;;
    --target) target="${2:?--target needs a directory}"; shift ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done
[[ "$snapshot" =~ ^(latest|[0-9a-f]{8,64})$ ]] || die "invalid snapshot id: $snapshot"
[[ -n "${RESTIC_PASSWORD:-}" ]] || die "RESTIC_PASSWORD is empty in .env"
[[ -d "$repo" ]] || die "repository not found: $repo"
image="$(pg_compose_image restic)" || die "restic image not found in compose"
export RESTIC_PASSWORD
restic_ro() { docker run --rm --network none -e RESTIC_PASSWORD -v "${repo}:/repo:ro" "$@"; }

if [[ "$list" == "true" ]]; then
  restic_ro "$image" -r local:/repo --no-lock snapshots
  exit 0
fi
[[ "$target" == /* && "$target" != *:* && ! -L "$target" ]] || die "target must be an absolute staging path"
target="$(realpath -m -- "$target")" || die "target path could not be resolved"
repo="$(realpath -e -- "$repo")" || die "repository path could not be resolved"
[[ "$target" != "/" && "$target" != "$repo" && "$target" != "$repo/"* && "$target" != *:* ]] \
  || die "target overlaps the repository or cannot be mounted safely"
umask 077
mkdir -p -- "$(dirname -- "$target")"
mkdir -- "$target" || die "target must be a new staging directory: $target"
restic_ro -v "${target}:/restore" "$image" -r local:/repo --no-lock \
  restore "$snapshot" --target /restore --verify ${includes[@]+"${includes[@]}"}
if [[ "${#includes[@]}" -eq 0 && -d "$target/backup" ]]; then
  python3 "$SCRIPT_DIR/../lib/recovery-sqlite.py" verify "$target/backup"
else
  echo "[restic-restore] partial or non-gateway snapshot: files verified, application checks not performed"
fi
echo "[restic-restore] restored snapshot ${snapshot} into ${target}"
