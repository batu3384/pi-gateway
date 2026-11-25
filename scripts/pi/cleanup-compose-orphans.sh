#!/usr/bin/env bash
# Compose'dan çıkarılmış servislerin orphan/test container'larını sil.
set -euo pipefail
log() { echo "[cleanup-orphans] $*"; }

REMOVED=(forgejo syncthing homepage uptime-kuma prometheus vm-test glance-test)
for name in "${REMOVED[@]}"; do
  if docker ps -a --format '{{.Names}}' | grep -qx "$name"; then
    docker rm -f "$name" >/dev/null
    log "silindi: $name"
  fi
done

log "OK"
