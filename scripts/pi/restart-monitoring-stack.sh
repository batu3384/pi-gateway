#!/usr/bin/env bash
# VictoriaMetrics + node-exporter (+ opsiyonel Grafana).
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
COMPOSE="${REMOTE_DIR}/compose"
[[ -d "$COMPOSE" ]] || { echo "[monitoring] HATA: compose yok"; exit 1; }
cd "$COMPOSE"
args=(--env-file ../.env --profile monitoring)
svcs=(victoriametrics node-exporter)
if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
  args+=(--profile grafana)
  svcs+=(grafana)
fi
exec docker compose "${args[@]}" up -d "${svcs[@]}"
