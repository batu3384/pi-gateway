#!/usr/bin/env bash
# AdGuard DNS hazir olana kadar bekler (port 53 + filtre yuklenmesi)
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
source "$SCRIPT_DIR/../lib/adguard-api.sh"
source "$SCRIPT_DIR/../lib/unbound-dnssec.sh"
AGH_ADMIN_USER="${AGH_ADMIN_USER:-admin}"
AGH_ADMIN_PASSWORD="${AGH_ADMIN_PASSWORD:-}"
ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}"
PI_STATIC_IP="${PI_STATIC_IP:-127.0.0.1}"
MIN_FILTER_RULES="${ADGUARD_MIN_FILTER_RULES:-100000}"
MAX_WAIT_SEC="${ADGUARD_BOOT_WAIT_SEC:-180}"
BASE="http://127.0.0.1:${ADGUARD_WEB_PORT}"
COOKIE="$(mktemp)"
trap 'rm -f "$COOKIE"' EXIT
log() { echo "[wait-adguard] $*"; }
[[ $# == 0 || ( $# == 1 && "$1" == --api-only ) ]] || exit 2
[[ "$MAX_WAIT_SEC" =~ ^[1-9][0-9]*$ && "$MIN_FILTER_RULES" =~ ^[0-9]+$ ]] || exit 2
authenticated=false
deadline=$((SECONDS + MAX_WAIT_SEC))
while (( SECONDS < deadline )); do
  if ! curl -fsS --max-time 2 -o /dev/null "${BASE}/"; then
    log "AdGuard API bekleniyor..."
  elif [[ "$authenticated" == false && -n "$AGH_ADMIN_PASSWORD" ]]; then
    if ! agh_login "$BASE" "$COOKIE" "$AGH_ADMIN_USER" "$AGH_ADMIN_PASSWORD" 1; then
      log "HATA: AdGuard API login basarisiz"
      exit 1
    fi
    authenticated=true
    continue
  elif [[ "${1:-}" == --api-only ]]; then
    if agh_dns_info "$BASE" "$COOKIE" 2>/dev/null | python3 -c 'import json,sys; sys.exit(not isinstance(json.load(sys.stdin), dict))' 2>/dev/null; then
      log "Yapılandırma API hazır; DNS ve filtreler henüz doğrulanmadı"
      exit 0
    fi
  elif dns_positive_a_ok "$PI_STATIC_IP" 53 1; then
    if ! rules="$(agh_enabled_rules "$BASE" "$COOKIE")"; then
      log "Filtre durumu okunamadı veya filtreleme kapalı"
    elif [[ "$rules" -ge "$MIN_FILTER_RULES" ]]; then
      log "DNS hazir (kurallar=${rules})"
      exit 0
    else
      log "DNS acik; filtre=${rules}/${MIN_FILTER_RULES} bekleniyor..."
    fi
  else
    log "DNS port 53 bekleniyor..."
  fi
  remaining=$((deadline - SECONDS))
  if (( remaining <= 0 )); then break; fi
  sleep "$((remaining < 3 ? remaining : 3))"
done
log "HATA: AdGuard DNS ${MAX_WAIT_SEC}s icinde hazir olmadi"
exit 1
