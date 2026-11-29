#!/usr/bin/env bash
# Code release snapshots on the Pi (taken before every deploy) and rollback.
#   deploy-release.sh snapshot          copy the current code tree (hardlinked, last 5 kept)
#   deploy-release.sh list              list snapshots, newest first
#   deploy-release.sh rollback [name]   restore a snapshot (default: newest) + post-deploy-code
# Pi-local state (.env, data, rendered configs) is excluded by deploy-rsync.filter.
set -euo pipefail
export LC_ALL=C.UTF-8
export REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
RELEASES="${PI_GATEWAY_RELEASES_DIR:-/var/lib/pi-gateway/releases}"
KEEP="${PI_GATEWAY_RELEASES_KEEP:-5}"
FILTER="${REMOTE_DIR}/scripts/lib/deploy-rsync.filter"
log() { echo "[deploy-release] $*"; }
die() { log "ERROR: $*" >&2; exit 1; }

snapshot() {
  [[ -f "$FILTER" ]] || { log "no rsync filter yet — snapshot skipped"; return 0; }
  mkdir -p "$RELEASES"
  local name prev
  name="$(date +%Y%m%d-%H%M%S)-$(cut -d' ' -f1 /var/lib/pi-gateway/deployed-version 2>/dev/null || echo unknown)"
  prev="$(ls -1d "$RELEASES"/*/ 2>/dev/null | tail -1 || true)"
  rsync -a --filter="merge ${FILTER}" ${prev:+--link-dest="$prev"} "${REMOTE_DIR}/" "${RELEASES}/${name}/"
  log "snapshot ${name}"
  ls -1d "$RELEASES"/*/ | head -n "-${KEEP}" | xargs -r rm -rf --
}

rollback() {
  local name="${1:-}" src
  if [[ -z "$name" ]]; then
    src="$(ls -1d "$RELEASES"/*/ 2>/dev/null | tail -1 || true)"
  else
    [[ "$name" =~ ^[0-9]{8}-[0-9]{6}-[A-Za-z0-9._-]+$ ]] || die "invalid snapshot name: $name"
    src="${RELEASES}/${name}/"
  fi
  [[ -n "$src" && -d "$src" ]] || die "no snapshot to roll back to"
  log "rolling back to $(basename "$src")"
  rsync -a --delete --filter="merge ${src}scripts/lib/deploy-rsync.filter" "$src" "${REMOTE_DIR}/"
  bash "${REMOTE_DIR}/scripts/pi/post-deploy-code.sh"
  printf '%s %s rollback\n' "$(basename "$src")" "$(date -u +%FT%TZ)" >/var/lib/pi-gateway/deployed-version
}

case "${1:-}" in
  snapshot) snapshot ;;
  list) ls -1t "$RELEASES" 2>/dev/null || true ;;
  rollback) rollback "${2:-}" ;;
  *) sed -n '2,6p' "$0"; exit 2 ;;
esac
