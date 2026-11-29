#!/usr/bin/env bash
# Install + enable oneshot: Tailscale IP:PORT DNAT (panel asset 404 fix)
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
log() { echo "[ts-panel-ports-unit] $*"; }
unit=pi-gateway-ts-panel-ports.service
src="$REMOTE_DIR/host/systemd/$unit"
[[ -f "$src" ]] || { log "HATA: $src yok"; exit 1; }
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/systemd-units.sh
source "$SCRIPT_DIR/../lib/systemd-units.sh"
pg_install_unit "$unit" "$REMOTE_DIR"
sudo systemctl daemon-reload
sudo systemctl enable "$unit"
# restart: RemainAfterExit oneshot'u tek seferde canli uygular
sudo systemctl restart "$unit" || {
  log "HATA: Tailscale panel portlari uygulanamadi"
  exit 1
}
log "Aktif: $unit"
