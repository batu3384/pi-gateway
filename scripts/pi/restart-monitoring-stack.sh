#!/usr/bin/env bash
# VictoriaMetrics + node-exporter (+ opsiyonel Grafana).
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || exit 1
[[ "${ENABLE_MONITORING:-true}" == "true" ]] || { echo "[monitoring] disabled"; exit 0; }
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
