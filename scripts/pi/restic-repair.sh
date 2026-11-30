#!/usr/bin/env bash
# Restic repo onarimi (corrupt pack / prune fail).
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/stack-health.sh
source "$SCRIPT_DIR/../lib/stack-health.sh"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[restic-repair] HATA: .env" >&2; exit 1; }
log() { echo "[restic-repair] $*"; }
[[ "${1:-}" == "--apply" ]] || {
  log "Refusing repair without --apply; check an independent backup first"
  exit 2
}

[[ "${ENABLE_RESTIC:-true}" == "true" ]] || { log "atlandi"; exit 0; }
[[ -n "${RESTIC_PASSWORD:-}" ]] || { log "HATA: RESTIC_PASSWORD bos"; exit 1; }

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

[[ -d "$RESTIC_REPOSITORY" ]] || { log "repo yok — atlandi"; exit 0; }

run_restic() {
  local cname="pi-gateway-restic-repair-$$-${RANDOM}"
  local rc=0
  timeout "$RESTIC_TIMEOUT_SEC" docker run --rm --name "$cname" --network none \
    -e RESTIC_PASSWORD \
    -e RESTIC_REPOSITORY=local:/repo \
    -v "${RESTIC_REPOSITORY}:/repo" \
    "$RESTIC_IMAGE" "$@" || rc=$?
  if [[ "$rc" -eq 124 || "$rc" -eq 137 ]]; then
    docker rm -f "$cname" >/dev/null 2>&1 || true
  fi
  return "$rc"
}

fix_repo_ownership() {
  local owner="${PI_USER:-}"
  if [[ -z "$owner" || "$owner" == "root" ]]; then
    owner="$(stat -c '%U' "$REMOTE_DIR" 2>/dev/null || echo "${USER:-root}")"
  fi
  [[ -n "$owner" && "$owner" != "root" ]] || return 0
  if [[ "${EUID}" -eq 0 ]]; then
    timeout 120 chown -R "${owner}:${owner}" "$RESTIC_REPOSITORY" 2>/dev/null \
      || log "WARN: chown atlandi — backup-pull rsync root dosyalarinda takilabilir"
  else
    timeout 120 sudo -n chown -R "${owner}:${owner}" "$RESTIC_REPOSITORY" 2>/dev/null \
      || log "WARN: chown atlandi — backup-pull rsync root dosyalarinda takilabilir"
  fi
}

export RESTIC_PASSWORD
run_restic unlock 2>/dev/null || true
# A healthy repository needs no repair: check first (metadata only, read-only).
if check_out="$(run_restic check 2>&1)"; then
  log "check OK — repair not needed"
else
  log "check failed — repairing index and snapshots"
  run_restic repair index || log "WARN: repair index"
  run_restic repair snapshots 2>/dev/null || true
  # "repair packs" needs explicit pack ids; take them from the check report.
  mapfile -t damaged < <(printf '%s\n' "$check_out" | grep -oE 'pack [0-9a-f]{64}' | awk '{print $2}' | sort -u)
  if [[ "${#damaged[@]}" -gt 0 ]]; then
    log "repair packs: ${#damaged[@]} damaged pack(s)"
    run_restic repair packs "${damaged[@]}" || log "WARN: repair packs failed"
  fi
  if ! run_restic snapshots --latest 1 >/dev/null 2>&1; then
    log "ERROR: repository still unreadable; preserve the independent copy"
    exit 1
  fi
  if ! run_restic check >/dev/null 2>&1; then
    log "ERROR: repository check failed; see the restore runbook before replacing it"
    exit 1
  fi
  log "repair OK"
fi
fix_repo_ownership
log "Tamamlandi"
