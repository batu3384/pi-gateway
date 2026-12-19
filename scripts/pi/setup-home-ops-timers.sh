#!/usr/bin/env bash
# Home-ops timer kurulumu: speedtest, deprem, ibb, dns-coverage, dns-weekly, container-watchdog, crowdsec-diary, modem-inventory
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
log() { echo "[home-ops-timers] $*"; }
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[home-ops-timers] HATA: .env dotenv parser hatasi" >&2; exit 1; }

# shellcheck source=../lib/systemd-units.sh
source "$SCRIPT_DIR/../lib/systemd-units.sh"
install_unit() {
  pg_install_unit "$1" "$REMOTE_DIR" || { log "HATA: $1 yok"; return 1; }
}

# Emekli kuma-report unit kalintilarini temizle
sudo systemctl disable --now pi-gateway-kuma-report.timer pi-gateway-kuma-report.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/pi-gateway-kuma-report.timer /etc/systemd/system/pi-gateway-kuma-report.service

for unit in \
  pi-gateway-speedtest.service pi-gateway-speedtest.timer \
  pi-gateway-quake.service pi-gateway-quake.timer \
  pi-gateway-ibb.service pi-gateway-ibb.timer \
  pi-gateway-dns-coverage.service pi-gateway-dns-coverage.timer \
  pi-gateway-dns-weekly.service pi-gateway-dns-weekly.timer \
  pi-gateway-container-watchdog.service pi-gateway-container-watchdog.timer \
  pi-gateway-crowdsec-diary.service pi-gateway-crowdsec-diary.timer \
  pi-gateway-netalert-new-device.service pi-gateway-netalert-new-device.timer
do
  install_unit "$unit"
done
if [[ "${MODEM_INVENTORY_ENABLED:-false}" == "true" ]] \
  && [[ -f /etc/pi-gateway/modem-inventory.env ]]; then
  install_unit pi-gateway-modem-inventory.service
  install_unit pi-gateway-modem-inventory.timer
fi
sudo systemctl daemon-reload
sudo systemctl enable --now \
  pi-gateway-speedtest.timer \
  pi-gateway-quake.timer \
  pi-gateway-ibb.timer \
  pi-gateway-dns-coverage.timer \
  pi-gateway-dns-weekly.timer \
  pi-gateway-container-watchdog.timer \
  pi-gateway-crowdsec-diary.timer
if [[ "${ENABLE_NETALERTX:-false}" == true || "${LAN_WATCH_ENABLED:-true}" == true ]]; then
  sudo systemctl enable --now pi-gateway-netalert-new-device.timer
else
  sudo systemctl disable --now pi-gateway-netalert-new-device.timer
fi
if [[ "${MODEM_INVENTORY_ENABLED:-false}" == "true" ]] \
  && [[ -f /etc/pi-gateway/modem-inventory.env ]]; then
  sudo systemctl enable --now pi-gateway-modem-inventory.timer
  sudo systemctl start pi-gateway-modem-inventory.service || \
    log "WARN: modem envanteri ilk snapshot basarisiz"
else
  sudo systemctl disable --now pi-gateway-modem-inventory.timer \
    pi-gateway-modem-inventory.service 2>/dev/null || true
fi
# OnBootSec geçmişse timer ilk scrape atlar — bir kez şimdi.
sudo systemctl start pi-gateway-ibb.service || log "WARN: ibb ilk scrape"
log "Yapılandırıldı: speedtest / quake / ibb / dns-coverage / dns-weekly / container-watch / crowdsec-diary"
