#!/usr/bin/env bash
# Pi 4B (4 GiB RAM) için Hermes unmanaged gateway ve oturum bellek profilini uygular/doğrular.
set -euo pipefail

HERMES_BIN="${HERMES_BIN:-$(command -v hermes 2>/dev/null || echo "${HOME}/.local/bin/hermes")}"
CHECK_ONLY=0
[[ "${1:-}" == "--check" ]] && CHECK_ONLY=1

log() { echo "[tune-hermes] $*"; }
die() { log "HATA: $*"; exit 1; }

[[ -x "$HERMES_BIN" ]] || die "hermes ikilisi bulunamadı: $HERMES_BIN"

# 4 GiB Pi 4B düşük bellek profili (Hermes config_defaults.py resmî anahtarları)
SETTINGS=(
  "runtime.malloc_arena_max=2"
  "max_concurrent_sessions=2"
  "max_live_sessions=3"
  "gateway.unmanaged_idle_exit_seconds=180"
  "kanban.max_in_progress=1"
  "kanban.max_in_progress_per_profile=1"
  "kanban.review_dispatch=false"
  "code_execution.max_session_kernels=2"
  "code_execution.kernel_idle_timeout=300"
  "lsp.idle_timeout=180.0"
  "terminal.container_memory=1024"
  "browser.inactivity_timeout=60"
  "updates.check=false"
)

cfg_path="$("$HERMES_BIN" config path)"
[[ -f "$cfg_path" ]] || die "config.yaml yok: $cfg_path"

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  drift=0
  for kv in "${SETTINGS[@]}"; do
    key="${kv%%=*}"
    want="${kv#*=}"
    got="$("$HERMES_BIN" config get "$key" 2>/dev/null | tail -n 1 | tr -d '\r')"
    if [[ "${got,,}" != "${want,,}" ]]; then
      log "DRIFT: $key = ${got:-<unset>} (beklenen: $want)"
      drift=1
    fi
  done
  [[ "$drift" -eq 0 ]] && log "OK: tüm 13 Hermes düşük RAM ayarı uyumlu ($cfg_path)"
  exit "$drift"
fi

backup="${cfg_path}.bak.$(date +%Y%m%d-%H%M%S)"
cp -a "$cfg_path" "$backup"
log "Yedek alındı: $backup"

for kv in "${SETTINGS[@]}"; do
  key="${kv%%=*}"
  want="${kv#*=}"
  "$HERMES_BIN" config set "$key" "$want" >/dev/null
  log "OK: $key = $want"
done

log "Tamamlandı: $cfg_path"
