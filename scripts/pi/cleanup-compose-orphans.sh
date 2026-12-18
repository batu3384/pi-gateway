#!/usr/bin/env bash
# Compose'dan çıkarılmış servislerin orphan/test container'larını sil.
set -euo pipefail
log() { echo "[cleanup-orphans] $*"; }

REMOVED=(forgejo syncthing homepage uptime-kuma prometheus vm-test glance-test)
for name in "${REMOVED[@]}"; do
  if grep -qx "$name" < <(docker ps -a --format '{{.Names}}'); then
    docker rm -f "$name" >/dev/null
    log "silindi: $name"
  fi
done

log "OK"
