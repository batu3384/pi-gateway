#!/usr/bin/env bash
# Config snapshot + optional restic (Docker). Must run as PI_USER with REMOTE_DIR set.
set -euo pipefail
# systemd Environment=REMOTE_DIR wins; never trust root's $USER alone
if [[ -z "${REMOTE_DIR:-}" ]]; then
  if [[ "${EUID}" -eq 0 ]]; then
    echo "[backup] HATA: root + REMOTE_DIR bos — /home/root'a yazma. systemd User= + Environment=REMOTE_DIR kullan." >&2
    exit 1
  fi
  REMOTE_DIR="/home/${USER}/pi-gateway"
fi
STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="$REMOTE_DIR/backups/$STAMP"
umask 077
mkdir -p "$REMOTE_DIR/backups"
STAGING="$(mktemp -d "$REMOTE_DIR/backups/.staging-$STAMP.XXXXXXXX")"
trap 'rm -rf "$STAGING"' EXIT
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# AdGuard container root:root yapabilir — snapshot icin duzelt (deploy/pull ile ayni exclude)
if [[ -x "$SCRIPT_DIR/fix-config-perms.sh" ]]; then
  REMOTE_DIR="$REMOTE_DIR" bash "$SCRIPT_DIR/fix-config-perms.sh" || true
fi
cp "$REMOTE_DIR/compose/docker-compose.yml" "$STAGING/"
mkdir -p "$STAGING/config"
# Plaintext snapshots keep only Caddy templates, never rendered or rollback files.
# AdGuardHome.yaml runtime state — restore: render-config + apply-adguard-*
rsync -a \
  --include 'caddy/Caddyfile.template' \
  --include 'caddy/Caddyfile.tls.template' \
  --exclude 'caddy/*' \
  --exclude 'adguard/AdGuardHome.yaml' \
  --exclude 'gatus/config.yaml' \
  --exclude 'tailscale/acl.hujson' \
  --exclude 'crowdsec/bouncer/local_api_credentials.yaml' \
  "$REMOTE_DIR/config/" "$STAGING/config/"
# .env sifreleri duz metin yedeklenmez — anahtar listesi yeterli (restic sifreli repo)
if [[ -f "$REMOTE_DIR/.env" ]]; then
  grep -E '^[A-Z][A-Z0-9_]*=' "$REMOTE_DIR/.env" | cut -d= -f1 | sort > "$STAGING/env-keys.txt"
fi
[[ ! -e "$DEST" && ! -L "$DEST" ]] || { echo "[backup] generation already exists" >&2; exit 1; }
mv -T -- "$STAGING" "$DEST"
echo "Backup saved: $DEST (.env, caddy/certs, AdGuardHome.yaml yok; restic sifreli data+certs)"
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
_PG_ENV_LIB="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
restic_failed=0
if [[ "${ENABLE_RESTIC:-true}" == "true" ]] && [[ ! -x "$REMOTE_DIR/scripts/pi/restic-backup.sh" ]]; then
  echo "[backup] HATA: restic-backup.sh yok veya executable degil" >&2
  notify_backup_fail "restic-backup.sh missing" || true
  exit 1
fi
if [[ -x "$REMOTE_DIR/scripts/pi/restic-backup.sh" ]]; then
  export REMOTE_DIR
  if restic_out="$(bash "$REMOTE_DIR/scripts/pi/restic-backup.sh" 2>&1)"; then
    printf '%s\n' "$restic_out"
  else
    printf '%s\n' "$restic_out"
    echo "[backup] WARN: restic hata (bildirim restic-backup icinden yapildi)" >&2
    restic_failed=1
  fi
fi
KEEP="${CONFIG_BACKUP_KEEP:-14}"
[[ "$KEEP" =~ ^(0|[1-9][0-9]{0,8})$ ]] || { echo "[backup] invalid CONFIG_BACKUP_KEEP" >&2; exit 1; }
if (( restic_failed == 0 && KEEP > 0 )); then
  generations=()
  for old in "$REMOTE_DIR"/backups/20*; do
    [[ "${old##*/}" =~ ^20[0-9]{6}-[0-9]{6}$ && -d "$old" && ! -L "$old" && -f "$old/docker-compose.yml" ]] || continue
    generations+=("$old")
  done
  for ((i=0; i<${#generations[@]}-KEEP; i++)); do
    [[ "${generations[i]}" < "$DEST" ]] || continue
    rm -rf -- "${generations[i]}"
  done
fi
exit "$restic_failed"
