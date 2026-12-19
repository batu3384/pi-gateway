#!/usr/bin/env bash
# VictoriaMetrics (+ opsiyonel Grafana 472) data dir ownership
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
log() { echo "[monitoring-data] $*"; }

[[ "${ENABLE_MONITORING:-true}" == "true" || "${ENABLE_GRAFANA:-false}" == "true" ]] || { log "atlandi (ENABLE_MONITORING/ENABLE_GRAFANA=false)"; exit 0; }

vm_dir="${REMOTE_DIR}/data/victoriametrics"
graf_dir="${REMOTE_DIR}/data/grafana"
graf_uid="${GRAFANA_UID:-472}"
graf_gid="${GRAFANA_GID:-472}"
[[ "${ENABLE_MONITORING:-true}" == "true" ]] && mkdir -p "$vm_dir"
if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
  mkdir -p "$graf_dir"
  if [[ "${EUID}" -eq 0 ]]; then
    chown -R "${graf_uid}:${graf_gid}" "$graf_dir"
  else
    sudo chown -R "${graf_uid}:${graf_gid}" "$graf_dir"
  fi
fi
log "OK victoriametrics=${vm_dir} grafana_enabled=${ENABLE_GRAFANA:-false}"
