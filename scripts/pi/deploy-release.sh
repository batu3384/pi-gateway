#!/usr/bin/env bash
# Code release snapshots on the Pi (taken before every deploy) and rollback.
#   deploy-release.sh snapshot          copy the current code tree without local secrets
#   deploy-release.sh list              list snapshots, newest first
#   deploy-release.sh rollback [name]   restore a snapshot (default: newest) + post-deploy-code
# Pi-local state (.env, data, rendered configs) is excluded by deploy-rsync.filter.
set -euo pipefail
export LC_ALL=C.UTF-8
export REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
RELEASES="${PI_GATEWAY_RELEASES_DIR:-/var/lib/pi-gateway/releases}"
FILTER="${PI_GATEWAY_RELEASE_FILTER:-${REMOTE_DIR}/scripts/lib/deploy-rsync.filter}"
STATE="${PI_GATEWAY_RELEASE_STATE:-/var/lib/pi-gateway}"
log() { echo "[deploy-release] $*"; }
die() { log "ERROR: $*" >&2; exit 1; }

snapshot() (
  [[ -f "$FILTER" ]] || die "missing release filter"
  install -d -m 700 "$RELEASES"
  chmod 700 "$RELEASES"
  local name stage version previous
  version="$(awk 'NR==1{print $1}' "$STATE/deployed-version" 2>/dev/null || true)"
  [[ "$version" =~ ^[A-Za-z0-9._-]+$ ]] || version=unknown
  name="$(date +%Y%m%d-%H%M%S)-${version}"
  [[ ! -e "$RELEASES/$name" ]] || die "snapshot already exists: $name"
  stage="$(mktemp -d "$RELEASES/.snapshot.XXXXXX")"
  trap 'rm -rf -- "$stage"' EXIT
  previous="$(ls -1d "$RELEASES"/[0-9]*/ 2>/dev/null | tail -1 || true)"
  # Publish only a complete snapshot; the trap removes an incomplete stage.
  rsync -a --filter="merge ${FILTER}" ${previous:+--link-dest="$previous"} "${REMOTE_DIR}/" "${stage}/"
  mv -- "$stage" "$RELEASES/$name"
  trap - EXIT
  log "snapshot ${name}"
)

rollback() {
  local name="${1:-}" src
  if [[ -z "$name" ]]; then
    src="$(ls -1d "$RELEASES"/*/ 2>/dev/null | tail -1 || true)"
  else
    [[ "$name" =~ ^[0-9]{8}-[0-9]{6}-[A-Za-z0-9._-]+$ ]] || die "invalid snapshot name: $name"
    src="${RELEASES}/${name}/"
  fi
  [[ -n "$src" && -d "$src" ]] || die "no snapshot to roll back to"
  local hook="${src}scripts/pi/post-deploy-code.sh"
  [[ -r "$hook" ]] || die "missing rollback hook"
  if grep -Eq '(setup|heal|repair)-openbot-|sync-fleet-routines' "$hook"; then
    die "legacy rollback hook can overwrite operator-managed agents"
  fi
  log "rolling back to $(basename "$src")"
  local attempt_marker
  attempt_marker="$(mktemp "$STATE/.deploy-attempted.XXXXXX")"
  printf '%s %s rollback\n' "$(basename "$src")" "$(date -u +%FT%TZ)" >"$attempt_marker"
  chmod 644 "$attempt_marker"
  mv -f -- "$attempt_marker" "$STATE/deploy-attempted"
  printf 'deploy-attempted %s\n' "$(cat "$STATE/deploy-attempted")" >> "$STATE/release-history"
  # A legacy snapshot must not roll back the tool that enforces the secret boundary.
  rsync -a --delete --exclude=/scripts/pi/deploy-release.sh --exclude=/scripts/lib/deploy-rsync.filter \
    --filter="merge ${FILTER}" "$src" "${REMOTE_DIR}/"
  bash "${REMOTE_DIR}/scripts/pi/post-deploy-code.sh"
  bash "${REMOTE_DIR}/scripts/pi/smoke-test.sh"
  local marker
  marker="$(mktemp "$STATE/.deployed-version.XXXXXX")"
  printf '%s %s rollback\n' "$(basename "$src")" "$(date -u +%FT%TZ)" >"$marker"
  chmod 644 "$marker"
  mv -f -- "$marker" "$STATE/deployed-version"
  printf 'deployed-version %s\n' "$(cat "$STATE/deployed-version")" >> "$STATE/release-history"
}

case "${1:-}" in
  snapshot) snapshot ;;
  list) ls -1t "$RELEASES" 2>/dev/null || true ;;
  rollback) rollback "${2:-}" ;;
  *) sed -n '2,6p' "$0"; exit 2 ;;
esac
