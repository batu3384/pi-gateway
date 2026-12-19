#!/usr/bin/env bash
# Deprem — AFAD+Kandilli HTTP poll → notify.sh → Jarvis. EEW değil.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${SCRIPT_DIR}/../lib/quake-alert.py"
_PG_ENV_LIB="${SCRIPT_DIR}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"

if [[ "${1:-}" == "--self-check" ]]; then
  python3 "$PY" --self-check
  exit 0
fi

export QUAKE_STATE="${QUAKE_STATE:-/var/lib/pi-gateway/quake-state.json}"
LOCK="${QUAKE_LOCK:-/var/lib/pi-gateway/quake.lock}"
mkdir -p "$(dirname "$LOCK")" "$(dirname "$QUAKE_STATE")"
# Önceki poll bitmeden yenisi → çift Telegram / state yarışı yok
exec 9>"$LOCK"
flock -n 9 || exit 0
STAGE_TMP="$(mktemp "${QUAKE_STATE}.stage.XXXXXX")"
trap 'rm -f "$STAGE_TMP"' EXIT INT TERM
# stderr journal'a kalsın (AFAD 500 vb.); stdout yalnız mesaj blokları
py_rc=0
out="$(timeout 20 python3 "$PY" --stage-state "$STAGE_TMP" 2> >(logger -t pi-gateway-quake -p user.warning))" || py_rc=$?
if [[ "$py_rc" -ne 0 ]]; then
  logger -t pi-gateway-quake -p user.warning "Deprem kaynakları erişilemedi (rc=${py_rc})" || true
  exit "$py_rc"
fi
[[ -n "${out// }" ]] || exit 0
notify_enabled || exit 0
send_ok=1
while IFS= read -r -d '' block; do
  [[ -n "${block// }" ]] || continue
  notify_send_message "$(printf '<b>🌍 Deprem Bildirimi</b>\n\n%s' "$(notify_escape_html "$block")")" "HTML" \
    || send_ok=0
done < <(printf '%s\n' "$out" | awk 'BEGIN{RS="---\n"; ORS="\0"} {gsub(/^[ \t\n]+|[ \t\n]+$/,""); if(length($0)) print}')
if [[ "$send_ok" -eq 1 && -s "$STAGE_TMP" ]]; then
  mv -f "$STAGE_TMP" "$QUAKE_STATE"
fi
exit 0
