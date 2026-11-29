#!/usr/bin/env bash
# AdGuard filtre yenileme timer kurulumu (idempotent)
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/systemd-units.sh
source "$SCRIPT_DIR/../lib/systemd-units.sh"

install_unit() {
  [[ -f "$REMOTE_DIR/host/systemd/$1" ]] || return 0
  pg_install_unit "$1" "$REMOTE_DIR"
}

for unit in \
  pi-gateway-adguard-filters.service \
  pi-gateway-adguard-filters.timer \
  pi-gateway-adguard-filters-failure.service; do
  install_unit "$unit"
done
sudo systemctl daemon-reload
sudo systemctl reset-failed pi-gateway-adguard-filters.service 2>/dev/null || true
sudo systemctl enable pi-gateway-adguard-filters.timer 2>/dev/null || true
sudo systemctl start pi-gateway-adguard-filters.timer 2>/dev/null || true
echo "[setup-adguard-timers] pi-gateway-adguard-filters.timer aktif"
