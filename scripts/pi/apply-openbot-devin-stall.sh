#!/usr/bin/env bash
# OpenBot Linux ARM64 app.asar icindeki Devin ACP sessizlik sinirini 5 dk -> 15 dk (9e5 ms) yapar.
# Idempotent: zaten yamaliysa islem yapmaz; upstream degisirse app.asar'a dokunmadan cikar.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCHER="${SCRIPT_DIR}/../lib/patch-openbot-asar.py"
OPENBOT_INSTALL_DIR="${OPENBOT_INSTALL_DIR:-/opt/OpenBot}"

log() { echo "[openbot-devin-stall] $*"; }

if [[ "${1:-}" == "--self-check" ]]; then
  python3 -B "$PATCHER" --self-check
  exit 0
fi

mode="${1:---apply}"
case "$mode" in
  --check|--apply|--revert) ;;
  *)
    echo "Kullanım: $0 [--check|--apply|--revert|--self-check]" >&2
    exit 2
    ;;
esac

rc=0
found=0
for slot in app staged; do
  asar="${OPENBOT_INSTALL_DIR}/${slot}/resources/app.asar"
  [[ -f "$asar" ]] || continue
  found=1
  if [[ "$mode" == "--check" ]]; then
    state="$(python3 -B "$PATCHER" --check "$asar" 2>&1)" || sub_rc=$?
    sub_rc="${sub_rc:-0}"
    log "${slot}: ${state}"
    if [[ "$slot" == "app" && "$sub_rc" -ne 0 ]]; then
      rc="$sub_rc"
    fi
    unset sub_rc
  elif [[ "$mode" == "--apply" ]]; then
    if out="$(python3 -B "$PATCHER" --apply "$asar" 2>&1)"; then
      log "${slot}: ${out}"
    else
      log "WARN: ${slot} uygulanamadı (OpenBot başlangıcı engellenmedi): ${out}"
      rc=1
    fi
  elif [[ "$mode" == "--revert" ]]; then
    if [[ -f "${asar}.orig" ]]; then
      out="$(python3 -B "$PATCHER" --revert "$asar" 2>&1)"
      log "${slot}: ${out}"
    else
      log "${slot}: yedek yok, atlandı"
    fi
  fi
done

if [[ "$found" -eq 0 ]]; then
  log "OpenBot app.asar bulunamadı (${OPENBOT_INSTALL_DIR})"
  exit 0
fi
exit "$rc"
