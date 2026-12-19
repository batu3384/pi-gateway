#!/usr/bin/env bash
# Code deploy: repo sync + privileged lib + OpenBot/notify hot path.
# Skip: bootstrap, compose canary, UFW/CrowdSec full post-deploy.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="${REMOTE_DIR}/scripts/pi"
log() { echo "[post-deploy-code] $*"; }

[[ -f "$REMOTE_DIR/.env" ]] || { log "HATA: .env yok"; exit 1; }
# shellcheck source=../lib/env-file.sh
source "${SCRIPT_DIR}/../lib/env-file.sh"
read_remote_dotenv || { log "HATA: .env parse"; exit 1; }

soft() {
  local name="$1" script="$2"
  log ">> $name"
  if REMOTE_DIR="$REMOTE_DIR" bash "$script"; then
    return 0
  fi
  log "WARN: $name basarisiz — devam"
  return 0
}

crit() {
  local name="$1" script="$2"
  log ">> $name"
  shift 2
  REMOTE_DIR="$REMOTE_DIR" bash "$script" "$@" || {
    log "HATA: $name"
    exit 1
  }
}

crit "Privileged scripts" "$SCRIPT_DIR/install-privileged-scripts.sh"
crit "AdGuard API" "$SCRIPT_DIR/wait-adguard-dns.sh" --api-only
crit "AdGuard DNS" "$SCRIPT_DIR/apply-adguard-dns.sh"
crit "AdGuard rewrites" "$SCRIPT_DIR/apply-adguard-rewrites.sh"
crit "AdGuard filters" "$SCRIPT_DIR/apply-adguard-filters.sh"
crit "AdGuard wait" "$SCRIPT_DIR/wait-adguard-dns.sh"
# Tek dosya bind mount + rsync rename = eski inode; restart yetmez, recreate sart
# (yoksa health unbound-stale-conf). Kisa kesinti AGH DoT fallback ile kapanir.
# shellcheck source=../lib/stack-health.sh
source "${SCRIPT_DIR}/../lib/stack-health.sh"
if unbound_conf_stale; then
  log ">> Unbound recreate (conf degisti)"
  (cd "$REMOTE_DIR/compose" && docker compose --env-file ../.env up -d --force-recreate --no-deps unbound) \
    || { log "ERROR: Unbound configuration could not be activated"; exit 1; }
fi
sudo systemctl reset-failed pi-gateway-adguard-filters.service 2>/dev/null || \
  log "WARN: AdGuard filter failed state reset"
soft "IPv6 ULA DNS" "$SCRIPT_DIR/ensure-ipv6-ula.sh"
soft "IPv6 RDNSS RA" "$SCRIPT_DIR/setup-rdnss-ra.sh"
if [[ "${ENABLE_NETALERTX:-true}" == "true" ]] \
  && grep -qx netalertx < <(docker ps -a --format '{{.Names}}' 2>/dev/null); then
  log ">> NetAlertX compose (cpu/mem limit + db)"
  (cd "$REMOTE_DIR/compose" && docker compose --env-file ../.env \
    --profile netalert up -d --no-deps netalertx) \
    || { log "ERROR: NetAlertX configuration could not be activated"; exit 1; }
  crit "NetAlert DB" "$SCRIPT_DIR/ensure-netalert-db-access.sh"
  crit "NetAlertX setup" "$SCRIPT_DIR/setup-netalertx.sh"
fi
soft "Config izinleri" "$SCRIPT_DIR/fix-config-perms.sh"
soft "SSD SMART timer" "$SCRIPT_DIR/setup-ssd-smart-timer.sh"

if [[ "${ENABLE_GRAFANA:-false}" != "true" ]] && grep -qx grafana < <(docker ps -a --format '{{.Names}}' 2>/dev/null); then
  docker stop grafana >/dev/null 2>&1 || true
  docker rm grafana >/dev/null 2>&1 || true
  log "Grafana container durduruldu/silindi (ENABLE_GRAFANA!=true; data/grafana korundu)"
fi
if [[ "${ENABLE_DOZZLE:-false}" != "true" ]]; then
  for _dsvc in dozzle docker-socket-proxy; do
    if grep -qx "$_dsvc" < <(docker ps -a --format '{{.Names}}' 2>/dev/null); then
      docker stop "$_dsvc" >/dev/null 2>&1 || true
      docker rm "$_dsvc" >/dev/null 2>&1 || true
      log "${_dsvc} container durduruldu/silindi (ENABLE_DOZZLE!=true)"
    fi
  done
  unset _dsvc
fi
if command -v tailscale >/dev/null 2>&1 && tailscale status >/dev/null 2>&1; then
  # setup-tailscale-serve.sh icinde setup-caddy-lan-ip.sh ve caddy reload zaten calisir
  soft "Tailscale panel HTTPS" "$SCRIPT_DIR/setup-tailscale-serve.sh"
elif [[ -n "${PI_STATIC_IP:-}" && -f "${REMOTE_DIR}/config/caddy/Caddyfile" ]]; then
  soft "LAN IP panel yollari" "$SCRIPT_DIR/setup-caddy-lan-ip.sh"
fi

if [[ "${OPENBOT_JARVIS_AUTOMATION:-false}" == true ]]; then
  soft "OpenBot read-only check" "$SCRIPT_DIR/verify-openbot-fleet.sh"
fi

soft "Home ops timers" "$SCRIPT_DIR/setup-home-ops-timers.sh"
soft "Notify transition self-check" "$SCRIPT_DIR/test-notify-transitions.sh"
soft "Host sertlestirme" "$SCRIPT_DIR/harden-host.sh"
log "Code post-deploy tamamlandi"
